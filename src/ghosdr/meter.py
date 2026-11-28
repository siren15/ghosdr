"""Relative signal-level metering for raw IQ blocks."""

import numpy as np


def meter_values(iq: np.ndarray) -> tuple[float, float]:
    """Return relative dBFS and spectral SNR for one IQ block."""
    iq = np.asarray(iq)
    if iq.size == 0:
        return -120.0, 0.0
    dbfs = 10.0 * np.log10(float(np.mean(np.abs(iq) ** 2)) + 1e-12)
    windowed = iq * np.hanning(iq.size)
    spectrum_db = 20.0 * np.log10(
        np.abs(np.fft.fftshift(np.fft.fft(windowed))) / iq.size + 1e-12
    )
    snr = float(np.max(spectrum_db) - np.median(spectrum_db))
    return float(dbfs), max(0.0, snr)


def gain_hint(dbfs: float) -> str:
    if dbfs > -6.0:
        return "Gain too high — reduce gain; IQ is near clipping."
    if dbfs < -75.0:
        return "Weak signal — raise gain or improve the antenna."
    return "Gain looks reasonable."
