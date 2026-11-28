from datetime import UTC, datetime
from pathlib import Path
from typing import Self
from urllib.parse import parse_qs, urlparse

import pytest

from ghosdr import satellites
from ghosdr.satellites import (
    BUNDLED_TLE_PATH,
    Location,
    LocationStore,
    PassTracker,
    TLEStore,
    format_pass_time,
)


def test_bundled_tles_include_all_noaa_satellites() -> None:
    store = TLEStore()

    parsed = store.parse(store.text())

    assert sorted(parsed) == sorted(item.norad for item in satellites.SATELLITES)
    assert all(len(lines) == 2 for lines in parsed.values())


def test_location_store_roundtrip(tmp_path: Path) -> None:
    store = LocationStore(tmp_path / "location.json")

    assert store.get() is None
    location = store.set(51.5074, -0.1278, 12.0)

    assert location.latitude == pytest.approx(51.5074)
    assert LocationStore(tmp_path / "location.json").get() == location


def test_location_store_rejects_invalid_coordinates(tmp_path: Path) -> None:
    store = LocationStore(tmp_path / "location.json")

    with pytest.raises(ValueError):
        store.set(91.0, 0.0)


def test_pass_tracker_predicts_upcoming_noaa_passes() -> None:
    tracker = PassTracker(TLEStore(BUNDLED_TLE_PATH, BUNDLED_TLE_PATH))

    passes = tracker.passes(
        Location(51.5, -0.1),
        hours=24,
        now=datetime(2026, 11, 28, 16, 0, tzinfo=UTC),
    )

    assert passes
    assert [item.aos for item in passes] == sorted(item.aos for item in passes)
    first = passes[0]
    assert first.name in {item.name for item in satellites.SATELLITES}
    assert first.duration_s > 0
    assert first.max_elevation >= 10.0
    assert first.doppler_hz != 0
    assert ":" in format_pass_time(first.aos)


def test_tle_refresh_writes_and_parses_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundled_lines = [
        line.strip() for line in BUNDLED_TLE_PATH.read_text().splitlines() if line.strip()
    ]
    blocks = {str(norad): "\n".join(bundled_lines[index : index + 3]) + "\n" for index, norad in zip(
        range(0, len(bundled_lines), 3), (25338, 28654, 33591)
    )}

    class FakeResponse:
        def __init__(self, text: str) -> None:
            self._text = text

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return self._text.encode()

    def fake_urlopen(url: str, timeout: int) -> FakeResponse:
        catnr = parse_qs(urlparse(url).query)["CATNR"][0]
        return FakeResponse(blocks[catnr])

    monkeypatch.setattr(satellites.urllib.request, "urlopen", fake_urlopen)
    path = tmp_path / "noaa.tle"
    store = TLEStore(path, BUNDLED_TLE_PATH)

    count = store.refresh()

    assert count == 3
    assert path.exists()
    assert sorted(store.parse(path.read_text())) == sorted(
        int(key) for key in blocks
    )
