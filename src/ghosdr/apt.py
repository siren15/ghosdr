"""Offline NOAA APT decoder for recorded FM audio."""

from __future__ import annotations

import math
import struct
import zlib

import numpy as np
from scipy.ndimage import uniform_filter1d
from scipy.signal import (
    butter,
    fftconvolve,
    find_peaks,
    hilbert,
    resample_poly,
    sosfiltfilt,
)

APT_RATE = 20_800
LINE_PIXELS = 2_080
SAMPLES_PER_PIXEL = APT_RATE // 4_160
_SYNC = np.repeat(np.array([-1, -1, 1, 1] * 7 + [-1] * 8), SAMPLES_PER_PIXEL)
_BANDPASS = butter(4, [1_800, 3_000], btype="bandpass", fs=APT_RATE, output="sos")


def decode_apt(samples: np.ndarray, sample_rate: float) -> np.ndarray:
    """Return one grayscale image row per decoded APT line."""

    data = np.asarray(samples, dtype=np.float32)
    rate = int(sample_rate)
    minimum = APT_RATE * 2
    if data.size < minimum:
        raise ValueError(f"Need at least {minimum / APT_RATE:.0f}s of audio")
    if rate != APT_RATE:
        factor = math.gcd(rate, APT_RATE)
        data = resample_poly(data, APT_RATE // factor, rate // factor)

    filtered = sosfiltfilt(_BANDPASS, data)
    envelope = np.abs(hilbert(filtered))
    detrended = envelope - uniform_filter1d(envelope, size=1_000, mode="nearest")
    correlation = fftconvolve(detrended, _SYNC[::-1], mode="valid")
    median = np.median(correlation)
    mad = max(np.median(np.abs(correlation - median)) * 1.4826, 1e-6)
    raw_score = (correlation - median) / mad
    score = np.clip(raw_score, -50, 50)

    line_length = LINE_PIXELS * SAMPLES_PER_PIXEL
    peaks, _ = find_peaks(correlation, distance=SAMPLES_PER_PIXEL * 40)
    peaks = peaks[np.argsort(correlation[peaks])[-40:]]
    positions: list[int] = []
    best = -np.inf
    for peak in peaks:
        aligned = []
        for index in range(8):
            expected = int(peak) + index * line_length
            if expected + line_length > envelope.size:
                break
            low = max(0, expected - 2 * SAMPLES_PER_PIXEL)
            high = min(correlation.size, expected + 2 * SAMPLES_PER_PIXEL + 1)
            aligned.append(low + int(np.argmax(correlation[low:high])))
        if len(aligned) < 2:
            continue
        strength = np.mean(np.log1p(np.maximum(raw_score[aligned], 0))) / 50
        quality = float(np.mean(score[aligned])) + 0.01 * len(aligned) + strength
        if quality > best:
            positions, best = aligned, quality
    if best < 8:
        raise ValueError("No APT sync found")

    rows = []
    for position in positions:
        block = envelope[position : position + line_length]
        rows.append(block.reshape(LINE_PIXELS, SAMPLES_PER_PIXEL).mean(axis=1))
    if len(rows) < 2:
        raise ValueError("Need at least two APT lines")

    pixels = np.stack(rows)
    sample = pixels[:, 40:-40]
    low, high = np.percentile(sample, [2, 98])
    if high <= low:
        high = low + 1.0
    return np.clip((pixels - low) * 255 / (high - low), 0, 255).astype(np.uint8)


def to_png(image: np.ndarray) -> bytes:
    """Encode an 8-bit grayscale image as PNG using only the standard library."""

    height, width = image.shape
    raw = b"".join(b"\x00" + image[row].tobytes() for row in range(height))

    def chunk(kind: bytes, payload: bytes) -> bytes:
        body = kind + payload
        return struct.pack(">I", len(payload)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )
