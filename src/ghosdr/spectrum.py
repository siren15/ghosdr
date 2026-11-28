from functools import lru_cache

import numpy as np
from scipy.fft import fft, fftshift


@lru_cache(maxsize=8)
def _window(size: int) -> np.ndarray:
    """Reuse the float32 Hann window; complex64 * float32 keeps the FFT fast."""
    return np.hanning(size).astype(np.float32)


@lru_cache(maxsize=8)
def _frequencies(size: int, sample_rate: float) -> np.ndarray:
    """Reuse the shifted frequency axis for a given block size and sample rate."""
    return np.fft.fftshift(np.fft.fftfreq(size, d=1 / sample_rate)).astype(np.float32)


def reduce_db(db: np.ndarray, max_points: int) -> np.ndarray:
    """Max-pool a dB spectrum down to at most ``max_points`` bins."""
    if len(db) <= max_points:
        return db
    step = max(1, -(-len(db) // max_points))
    padded = np.pad(db, (0, -len(db) % step), constant_values=-np.inf)
    return padded.reshape(-1, step).max(axis=1)


def spectrum(
    iq: np.ndarray,
    center_freq: float,
    sample_rate: float,
    max_points: int = 2000,
) -> tuple[np.ndarray, np.ndarray]:
    """Return MHz axis and peak-hold dB spectrum, binned for the browser."""
    iq = np.asarray(iq)
    power = fftshift(fft(iq * _window(iq.size)))
    db = 20 * np.log10(np.abs(power) / iq.size + 1e-12)
    mhz = (_frequencies(iq.size, float(sample_rate)) + float(center_freq)) / 1e6

    step = max(1, -(-len(db) // max_points))
    db = np.pad(db, (0, -len(db) % step), constant_values=-np.inf).reshape(-1, step).max(axis=1)
    mhz = np.pad(mhz, (0, -len(mhz) % step), mode="edge").reshape(-1, step).mean(axis=1)
    return mhz, db
