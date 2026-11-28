from fractions import Fraction

import numpy as np
import pyModeS as pms
from scipy.signal import find_peaks, resample_poly

from ghosdr.device.stream import SAMPLE_RATE

_PREAMBLE_HIGH = np.array([0, 2, 4, 7])
_PREAMBLE_LOW = np.array([1, 3, 5, 6, 8, 9, 10, 11, 12, 13, 14, 15])
_LONG_DF = {16, 17, 18, 20, 21}


def _candidates(power: np.ndarray) -> np.ndarray:
    cumulative = np.concatenate(([0.0], np.cumsum(power)))
    starts = np.arange(len(power) - 16)
    high = np.zeros_like(starts, dtype=float)
    low = np.zeros_like(starts, dtype=float)
    for index in _PREAMBLE_HIGH:
        high += cumulative[starts + index + 1] - cumulative[starts + index]
    for index in _PREAMBLE_LOW:
        low += cumulative[starts + index + 1] - cumulative[starts + index]
    score = (high - low) / (high + low + 1e-12)
    return find_peaks(score, height=0.4, distance=100)[0]


def decode_adsb(iq: np.ndarray, sample_rate: float = SAMPLE_RATE) -> list[dict]:
    """Demodulate Mode S at 2 MS/s and return CRC-valid ADS-B messages."""
    ratio = Fraction(SAMPLE_RATE, round(sample_rate))
    if ratio != 1:
        iq = resample_poly(iq, ratio.numerator, ratio.denominator)
    power = np.abs(iq) ** 2

    messages: list[dict] = []
    for start in _candidates(power):
        bits_at = start + 16
        if bits_at + 16 > len(power):
            continue

        head = power[bits_at:bits_at + 16:2] > power[bits_at + 1:bits_at + 17:2]
        df = (int(np.packbits(head)[0]) >> 3) & 0x1F
        length = 112 if df in _LONG_DF else 56
        end = bits_at + length * 2
        if end > len(power):
            continue

        bits = power[bits_at:end:2] > power[bits_at + 1:end:2]
        raw = np.packbits(bits).tobytes().hex().upper()
        message = pms.Message(raw)
        if not message.crc_valid:
            continue

        try:
            decoded = message.decode()
        except pms.DecodeError:
            decoded = {}
        if not isinstance(decoded, dict):
            decoded = {}

        messages.append({
            "icao": message.icao,
            "df": message.df,
            "callsign": decoded.get("callsign", ""),
            "altitude": decoded.get("altitude"),
            "speed": decoded.get("groundspeed"),
            "track": decoded.get("track"),
            "vertical_rate": decoded.get("vertical_rate"),
            "latitude": decoded.get("latitude"),
            "longitude": decoded.get("longitude"),
            "raw": raw,
        })
    return messages
