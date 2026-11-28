import numpy as np

from ghosdr.finder import (
    describe_frequency,
    find_peaks,
    rank_candidates,
    suggested_mode,
)


def test_find_peaks_returns_strongest_local_maxima() -> None:
    mhz = np.array([99.8, 99.9, 100.0, 100.1, 100.2, 121.4, 121.5, 121.6])
    db = np.array([-90, -80, -40, -80, -90, -90, -50, -90])

    assert find_peaks(mhz, db) == [(100.0, -40.0), (121.5, -50.0)]


def test_rank_candidates_merges_nearby_peaks_and_labels_them() -> None:
    candidates = rank_candidates(
        [(100.0, -40.0), (100.1, -39.0), (121.5, -50.0), (1090.0, -30.0)]
    )

    assert [candidate.frequency_mhz for candidate in candidates] == [1090.0, 100.1, 121.5]
    assert [candidate.mode for candidate in candidates] == [None, "FM", "AM"]
    assert candidates[1].service == "FM broadcast"
    assert candidates[2].service == "Airband voice"


def test_frequency_helpers_cover_known_bands() -> None:
    assert describe_frequency(28.4) == "10 m ham"
    assert suggested_mode(28.4) == "USB"
    assert describe_frequency(162.55) == "NOAA weather"
    assert suggested_mode(446.0) == "FM"
