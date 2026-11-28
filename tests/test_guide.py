from ghosdr.guide import GUIDE_STOPS
from ghosdr.waterfall import BANDS


def test_guided_stops_are_inside_known_bands() -> None:
    assert GUIDE_STOPS
    assert len({stop.title for stop in GUIDE_STOPS}) == len(GUIDE_STOPS)
    for stop in GUIDE_STOPS:
        low, high = BANDS[stop.band]
        assert low <= stop.frequency_mhz <= high
        assert stop.mode in {"FM", "AM", "USB", "LSB", "CW"}
        assert stop.description
        assert stop.tip
