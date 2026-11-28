from types import SimpleNamespace

import numpy as np
from pyModeS.position import cprNL
from pyModeS.util import crc

from ghosdr.plane import AircraftTracker

_ICAO = 0x406B90
_CALLSIGN = "8D406B902015A678D4D220AA4BDA"
_STREAM = SimpleNamespace(sample_rate=2_000_000)


def _raw(bits: str) -> str:
    value = (17 << 107) | (_ICAO << 80) | (int(bits, 2) << 24)
    return f"{value | crc(f'{value:028X}'):028X}"


def _velocity_message() -> str:
    bits = (
        f"{19:05b}{1:03b}00"
        "000"
        f"{0:01b}{100:010b}{0:01b}{200:010b}"
        f"{0:01b}0{9:09b}00"
        "0"
        "0000000"
    )
    return _raw(bits)


def _position_message(cpr_format: int, lat: float, lon: float) -> str:
    d_lat = 360 / (60 if cpr_format == 0 else 59)
    zones = cprNL(lat) - cpr_format
    d_lon = 360 / zones if zones else 360
    lat_raw = round((lat % d_lat) / d_lat * 131072) % 131072
    lon_raw = round((lon % d_lon) / d_lon * 131072) % 131072
    ac = 0x1690  # 35,000 ft, 25 ft encoding
    ac12 = ((ac >> 7) << 6) | (ac & 0x3F)
    bits = (
        f"{10:05b}00"
        "1"
        f"{ac12:012b}"
        "1"
        f"{cpr_format:01b}"
        f"{lat_raw:017b}"
        f"{lon_raw:017b}"
    )
    return _raw(bits)


def _iq(raw: str) -> np.ndarray:
    bits = np.unpackbits(np.frombuffer(bytes.fromhex(raw), dtype=np.uint8))
    half_bits = [1, 0, 1, 0, 0, 0, 0, 1] + [0] * 8
    for bit in bits:
        half_bits += [1, 0] if bit else [0, 1]
    iq = np.zeros(4000, dtype=np.complex64)
    iq[100:100 + len(half_bits)][np.array(half_bits, dtype=bool)] = 1
    return iq


def test_tracker_merges_fields_per_icao() -> None:
    tracker = AircraftTracker(_STREAM)
    tracker.feed(_iq(_CALLSIGN), 2_000_000, 1.0)
    tracker.feed(_iq(_velocity_message()), 2_000_000, 1.5)

    record = tracker.aircraft[0]
    assert record["icao"] == "406B90"
    assert record["callsign"] == "EZY85MH"
    assert record["speed"] == 222
    assert round(record["track"]) == 26
    assert record["vertical_rate"] == 512


def test_tracker_resolves_cpr_position() -> None:
    tracker = AircraftTracker(_STREAM)
    for index, (lat, lon) in enumerate(
        [(51.50, -0.50), (51.51, -0.49), (51.52, -0.48)]
    ):
        for cpr_format in (0, 1):
            tracker.feed(
                _iq(_position_message(cpr_format, lat, lon)),
                2_000_000,
                1.0 + index + cpr_format * 0.1,
            )

    record = tracker.aircraft[0]
    assert 51.51 < record["latitude"] < 51.53
    assert -0.50 < record["longitude"] < -0.47
    assert record["altitude"] == 35000


def test_tracker_prunes_stale_aircraft() -> None:
    tracker = AircraftTracker(_STREAM, ttl=10.0)
    tracker.feed(_iq(_CALLSIGN), 2_000_000, 1.0)
    assert len(tracker.aircraft) == 1

    tracker.feed(np.zeros(4000, dtype=np.complex64), 2_000_000, 100.0)
    assert tracker.aircraft == []
