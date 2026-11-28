"""RDS decoder for FM broadcast IQ or demodulated MPX captures."""

from __future__ import annotations

import math

import numpy as np
from scipy.signal import butter, fftconvolve, resample_poly, sosfiltfilt

PILOT_HZ = 19_000.0
SUBCARRIER_HZ = 57_000.0
BIT_RATE = 1_187.5
MPX_RATE = 171_000.0
_G = 0x5B9
_OFFSET = {"A": 0x0FC, "B": 0x198, "C": 0x168, "Cp": 0x350, "D": 0x1B4}
_SEQUENCE = ("A", "B", ("C", "Cp"), "D")
_PTY = (
    "None", "News", "Current Affairs", "Information", "Sport", "Education",
    "Drama", "Culture", "Science", "Varied", "Pop Music", "Rock Music",
    "Easy Listening", "Light Classical", "Serious Classical", "Other Music",
    "Weather", "Finance", "Children", "Social Affairs", "Religion", "Phone In",
    "Travel", "Leisure", "Jazz", "Country", "National Music", "Oldies",
    "Folk Music", "Documentary", "Alarm Test", "Alarm",
)


def syndrome(block: int) -> int:
    """Return the 10-bit remainder of a 26-bit RDS block."""

    register = 0
    for shift in range(25, -1, -1):
        register = (register << 1) | ((block >> shift) & 1)
        if register & 0x400:
            register ^= _G
    return register & 0x3FF


_ERR1 = {syndrome(1 << bit): 1 << bit for bit in range(26)}


def checkword(info: int, offset: str) -> int:
    """Return check bits for 16 info bits and a named offset word."""

    return syndrome(info << 10) ^ _OFFSET[offset]


def make_block(info: int, offset: str) -> int:
    """Build a 26-bit block: 16 info bits plus 10 check bits."""

    return (info << 10) | checkword(info, offset)


def match_offset(block: int) -> str | None:
    """Return the offset word a clean block decodes to."""

    result = syndrome(block)
    return next((name for name, word in _OFFSET.items() if word == result), None)


def correct_block(block: int, offset: str) -> tuple[int, bool]:
    """Validate a block against its expected offset, repairing one bit error."""

    difference = syndrome(block) ^ _OFFSET[offset]
    if difference == 0:
        return block >> 10, True
    error = _ERR1.get(difference)
    if error is not None:
        return (block ^ error) >> 10, True
    return block >> 10, False


def _bandpass(data: np.ndarray, rate: float, low: float, high: float) -> np.ndarray:
    sos = butter(4, [low / (rate / 2), high / (rate / 2)], btype="bandpass", output="sos")
    return sosfiltfilt(sos, data)


def _lowpass(data: np.ndarray, rate: float, cutoff: float) -> np.ndarray:
    sos = butter(4, cutoff / (rate / 2), btype="low", output="sos")
    return sosfiltfilt(sos, data)


def demod_bits(mpx: np.ndarray, rate: float = MPX_RATE) -> list[int]:
    """Demodulate differentially encoded RDS bits from an MPX capture."""

    pilot = _bandpass(mpx, rate, PILOT_HZ - 500, PILOT_HZ + 500)
    reference = _bandpass(pilot**3, rate, SUBCARRIER_HZ - 800, SUBCARRIER_HZ + 800)
    reference /= math.sqrt(float(np.mean(reference**2))) + 1e-12
    rds = _bandpass(mpx, rate, SUBCARRIER_HZ - 2_400, SUBCARRIER_HZ + 2_400)
    baseband = _lowpass(rds * reference, rate, 2_400)

    samples_per_bit = rate / BIT_RATE
    half = int(samples_per_bit // 2)
    matched = np.concatenate((np.ones(half), -np.ones(half)))
    correlation = fftconvolve(baseband, matched[::-1], mode="same")

    count = int(mpx.size / samples_per_bit) - 2
    symbols = np.arange(count)
    fallback, best_energy = 0, -1.0
    for offset in range(int(samples_per_bit)):
        index = (offset + symbols * samples_per_bit).astype(int)
        index = index[index < correlation.size]
        energy = float(np.sum(np.abs(correlation[index])))
        if energy > best_energy:
            fallback, best_energy = offset, energy
        decided = (correlation[index] > 0).astype(np.uint8)
        bits = np.bitwise_xor(decided[1:], decided[:-1])
        if decode_bitstream(bits[:2_080])["pi"] is not None:
            return bits.tolist()
    index = (fallback + symbols * samples_per_bit).astype(int)
    index = index[index < correlation.size]
    decided = (correlation[index] > 0).astype(np.uint8)
    return np.bitwise_xor(decided[1:], decided[:-1]).tolist()


def _read_block(bits: np.ndarray, at: int) -> int:
    block = 0
    for bit in bits[at : at + 26]:
        block = (block << 1) | int(bit)
    return block


def _char(byte: int) -> str:
    return chr(byte) if 32 <= byte <= 126 else " "


def _af_freq(code: int) -> float | None:
    return round(87.5 + code * 0.1, 1) if 1 <= code <= 204 else None


def _clock(mjd: int, hour: int, minute: int, sense: int, offset: int) -> str | None:
    if not mjd or hour >= 24 or minute >= 60:
        return None
    years = int((mjd - 15078.2) / 365.25)
    months = int((mjd - 14956.1 - int(years * 365.25)) / 30.6001)
    day = mjd - 14956 - int(years * 365.25) - int(months * 30.6001)
    skip = 1 if months in (14, 15) else 0
    year, month = years + skip + 1900, months - 1 - skip * 12
    sign = "-" if sense else "+"
    return (
        f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d} "
        f"{sign}{offset // 2:02d}:{(offset % 2) * 30:02d}"
    )


class _Groups:
    def __init__(self) -> None:
        self.pi: int | None = None
        self.ps = [" "] * 8
        self.rt = [" "] * 64
        self.rt_ab: int | None = None
        self.pty: int | None = None
        self.tp: int | None = None
        self.ta: int | None = None
        self.ct: str | None = None
        self.af: set[float] = set()

    def add(self, blocks: list[int]) -> None:
        pi, header, third, fourth = blocks
        self.pi = pi
        group = (header >> 12) & 0xF
        version_b = (header >> 11) & 1
        self.tp = (header >> 10) & 1
        self.pty = (header >> 5) & 0x1F
        if group == 0:
            self.ta = (header >> 4) & 1
            index = header & 3
            self.ps[index * 2] = _char(fourth >> 8)
            self.ps[index * 2 + 1] = _char(fourth & 0xFF)
            if not version_b:
                for code in (third >> 8, third & 0xFF):
                    frequency = _af_freq(code)
                    if frequency is not None:
                        self.af.add(frequency)
        elif group == 2:
            ab = (header >> 4) & 1
            if ab != self.rt_ab:
                self.rt = [" "] * 64
                self.rt_ab = ab
            index = header & 0xF
            if version_b:
                self.rt[index * 2] = _char(fourth >> 8)
                self.rt[index * 2 + 1] = _char(fourth & 0xFF)
            else:
                for position, byte in enumerate(
                    (third >> 8, third & 0xFF, fourth >> 8, fourth & 0xFF)
                ):
                    self.rt[index * 4 + position] = _char(byte)
        elif group == 4 and not version_b:
            mjd = ((header & 3) << 15) | (third >> 1)
            hour = ((third & 1) << 4) | (fourth >> 12)
            minute = (fourth >> 6) & 0x3F
            self.ct = _clock(mjd, hour, minute, (fourth >> 5) & 1, fourth & 0x1F)

    def state(self) -> dict:
        return {
            "pi": f"{self.pi:04X}" if self.pi is not None else None,
            "ps": "".join(self.ps).strip(),
            "pty": _PTY[self.pty] if self.pty is not None else None,
            "tp": self.tp,
            "ta": self.ta,
            "rt": "".join(self.rt).rstrip(),
            "ct": self.ct,
            "af": sorted(self.af),
        }


def decode_bitstream(bits: list[int] | np.ndarray) -> dict:
    """Recover station text from raw RDS data bits."""

    stream = np.asarray(bits, dtype=np.uint8)
    for polarity in (0, 1):
        current = stream ^ polarity
        groups = _Groups()
        index = 0
        while index + 104 <= current.size:
            blocks = [_read_block(current, index + step * 26) for step in range(4)]
            info: list[int] = []
            good = 0
            for step, block in enumerate(blocks):
                offsets = _SEQUENCE[step]
                offsets = offsets if isinstance(offsets, tuple) else (offsets,)
                for offset in offsets:
                    value, valid = correct_block(block, offset)
                    if valid:
                        info.append(value)
                        good += 1
                        break
                else:
                    info.append(block >> 10)
            if good >= 4:
                groups.add(info)
                index += 104
            else:
                index += 1
        if groups.pi is not None:
            return groups.state()
    return _Groups().state()


def decode_mpx(mpx: np.ndarray, rate: float = MPX_RATE) -> dict:
    """Decode station text from a demodulated FM composite signal."""

    return decode_bitstream(demod_bits(np.asarray(mpx), rate))


def decode_iq(iq: np.ndarray, rate: float) -> dict:
    """FM-demodulate complex IQ samples into MPX, then decode RDS."""

    samples = np.asarray(iq)
    if samples.size < 2:
        return _Groups().state()
    demodulated = np.angle(samples[1:] * np.conj(samples[:-1]))
    factor = math.gcd(int(rate), int(MPX_RATE))
    mpx = (
        demodulated
        if int(rate) == int(MPX_RATE)
        else resample_poly(demodulated, int(MPX_RATE) // factor, int(rate) // factor)
    )
    return decode_mpx(mpx)
