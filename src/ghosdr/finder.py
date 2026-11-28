"""Signal-finder helpers: peak detection and beginner-friendly labels."""

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Candidate:
    frequency_mhz: float
    strength_db: float
    service: str
    mode: str | None


def find_peaks(
    mhz: np.ndarray,
    db: np.ndarray,
    *,
    min_separation_mhz: float = 0.1,
    max_results: int = 5,
) -> list[tuple[float, float]]:
    """Return strongest local maxima from one spectrum snapshot."""
    mhz = np.asarray(mhz)
    db = np.asarray(db)
    if len(db) < 3:
        return []
    threshold = max(float(np.percentile(db, 50)) + 6.0, -95.0)
    peaks = [
        (float(mhz[index]), float(db[index]))
        for index in range(1, len(db) - 1)
        if db[index] >= threshold
        and db[index] >= db[index - 1]
        and db[index] > db[index + 1]
    ]
    peaks.sort(key=lambda peak: peak[1], reverse=True)
    selected: list[tuple[float, float]] = []
    for frequency, strength in peaks:
        if all(
            abs(frequency - other) >= min_separation_mhz for other, _ in selected
        ):
            selected.append((frequency, strength))
            if len(selected) == max_results:
                break
    return selected


def rank_candidates(
    peaks: list[tuple[float, float]],
    *,
    min_separation_mhz: float = 0.2,
    max_results: int = 8,
) -> list[Candidate]:
    """Merge peaks from multiple snapshots into clickable candidates."""
    selected: list[tuple[float, float]] = []
    for frequency, strength in sorted(peaks, key=lambda peak: peak[1], reverse=True):
        if all(
            abs(frequency - other) >= min_separation_mhz for other, _ in selected
        ):
            selected.append((frequency, strength))
            if len(selected) == max_results:
                break
    return [
        Candidate(
            frequency_mhz=frequency,
            strength_db=strength,
            service=describe_frequency(frequency),
            mode=suggested_mode(frequency),
        )
        for frequency, strength in selected
    ]


def describe_frequency(frequency_mhz: float) -> str:
    if 88.0 <= frequency_mhz <= 108.0:
        return "FM broadcast"
    if 1080.0 <= frequency_mhz <= 1100.0:
        return "ADS-B data"
    if 118.0 <= frequency_mhz <= 137.0:
        return "Airband voice"
    if 162.0 <= frequency_mhz <= 163.0:
        return "NOAA weather"
    if 28.0 <= frequency_mhz <= 30.0:
        return "10 m ham"
    if 50.0 <= frequency_mhz <= 54.0:
        return "6 m ham"
    if 144.0 <= frequency_mhz <= 148.0:
        return "2 m ham"
    if 420.0 <= frequency_mhz <= 450.0:
        return "70 cm ham"
    return "Unlabeled signal"


def suggested_mode(frequency_mhz: float) -> str | None:
    if 1080.0 <= frequency_mhz <= 1100.0:
        return None
    if 28.0 <= frequency_mhz <= 30.0 or 50.0 <= frequency_mhz <= 54.0:
        return "USB"
    if 118.0 <= frequency_mhz <= 137.0:
        return "AM"
    if 88.0 <= frequency_mhz <= 108.0 or 162.0 <= frequency_mhz <= 163.0:
        return "FM"
    if 144.0 <= frequency_mhz <= 148.0 or 420.0 <= frequency_mhz <= 450.0:
        return "FM"
    return "FM"
