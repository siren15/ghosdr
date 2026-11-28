"""NOAA APT pass prediction from cached TLEs."""

from __future__ import annotations

import json
import math
import os
import time
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from skyfield.api import EarthSatellite, load, wgs84

DEFAULT_TLE_PATH = Path(
    os.getenv("GHOSDR_TLE", str(Path.home() / ".ghosdr" / "noaa.tle"))
)
DEFAULT_LOCATION_PATH = Path(
    os.getenv("GHOSDR_LOCATION", str(Path.home() / ".ghosdr" / "location.json"))
)
BUNDLED_TLE_PATH = Path(__file__).with_name("noaa.tle")
CELESTRAK_URL = "https://celestrak.org/NORAD/elements/gp.php?CATNR={catnr}&FORMAT=tle"
C_LIGHT_KM_S = 299_792.458
MIN_ELEVATION_DEG = 10.0


@dataclass(frozen=True)
class Satellite:
    norad: int
    name: str
    frequency_mhz: float


SATELLITES = (
    Satellite(25338, "NOAA 15", 137.620),
    Satellite(28654, "NOAA 18", 137.9125),
    Satellite(33591, "NOAA 19", 137.100),
)


@dataclass(frozen=True)
class Location:
    latitude: float
    longitude: float
    elevation_m: float = 0.0


@dataclass(frozen=True)
class SatellitePass:
    name: str
    frequency_mhz: float
    aos: datetime
    peak: datetime
    los: datetime
    max_elevation: float
    doppler_hz: float

    @property
    def duration_s(self) -> float:
        return (self.los - self.aos).total_seconds()

    @property
    def doppler_khz(self) -> float:
        return self.doppler_hz / 1_000.0


def format_pass_time(moment: datetime) -> str:
    """Format a pass time in the browser's local timezone."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone().strftime("%a %H:%M")


def _as_utc(moment: datetime | None) -> datetime:
    now = moment or datetime.now(UTC)
    return now if now.tzinfo is not None else now.replace(tzinfo=UTC)


class TLEStore:
    """Cached TLEs with a bundled fallback for offline startup."""

    def __init__(
        self,
        path: str | Path | None = None,
        bundled: str | Path | None = None,
    ) -> None:
        self._path = Path(path) if path is not None else DEFAULT_TLE_PATH
        self._bundled = (
            Path(bundled) if bundled is not None else BUNDLED_TLE_PATH
        )

    def text(self) -> str:
        for candidate in (self._path, self._bundled):
            try:
                text = candidate.read_text()
            except OSError:
                continue
            if self.parse(text):
                return text
        return ""

    def age_days(self) -> float | None:
        for candidate in (self._path, self._bundled):
            try:
                modified = candidate.stat().st_mtime
            except OSError:
                continue
            return max(0.0, (time.time() - modified) / 86_400)
        return None

    def refresh(self) -> int:
        """Fetch current TLEs and return the number of NOAA satellites found."""
        payload: list[str] = []
        for satellite in SATELLITES:
            url = CELESTRAK_URL.format(catnr=satellite.norad)
            with urllib.request.urlopen(url, timeout=10) as response:
                text = response.read().decode("utf-8")
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            if len(lines) < 3 or not lines[1].startswith("1 ") or not lines[2].startswith("2 "):
                raise ValueError(f"No TLE returned for {satellite.name}")
            payload.extend(lines[:3])
        content = "\n".join(payload) + "\n"
        parsed = self.parse(content)
        if len(parsed) != len(SATELLITES):
            raise ValueError("Fetched TLEs did not include all NOAA satellites")
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(content)
        return len(parsed)

    @staticmethod
    def parse(text: str) -> dict[int, tuple[str, str]]:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        wanted = {satellite.norad for satellite in SATELLITES}
        found: dict[int, tuple[str, str]] = {}
        for index in range(0, len(lines) - 2, 3):
            first, second = lines[index + 1], lines[index + 2]
            if not first.startswith("1 ") or not second.startswith("2 "):
                continue
            try:
                norad = int(first[2:7])
            except ValueError:
                continue
            if norad in wanted:
                found[norad] = (first, second)
        return found


class LocationStore:
    """Persisted observer location for pass predictions."""

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path) if path is not None else DEFAULT_LOCATION_PATH

    def get(self) -> Location | None:
        try:
            raw = json.loads(self._path.read_text())
            location = Location(
                float(raw["latitude"]),
                float(raw["longitude"]),
                float(raw.get("elevation_m", 0)),
            )
        except (OSError, ValueError, TypeError, KeyError):
            return None
        return location if self._valid(location) else None

    def set(
        self, latitude: float, longitude: float, elevation_m: float = 0.0
    ) -> Location:
        location = Location(float(latitude), float(longitude), float(elevation_m))
        if not self._valid(location):
            raise ValueError("Latitude must be -90..90 and longitude -180..180")
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(
            json.dumps(
                {
                    "latitude": location.latitude,
                    "longitude": location.longitude,
                    "elevation_m": location.elevation_m,
                },
                indent=2,
            )
        )
        return location

    @staticmethod
    def _valid(location: Location) -> bool:
        return (
            -90.0 <= location.latitude <= 90.0
            and -180.0 <= location.longitude <= 180.0
            and math.isfinite(location.elevation_m)
        )


class PassTracker:
    """Compute upcoming NOAA APT passes from cached TLEs."""

    def __init__(self, tle_store: TLEStore | None = None) -> None:
        self.tles = tle_store or TLEStore()

    def passes(
        self,
        location: Location,
        *,
        hours: float = 48.0,
        min_elevation: float = MIN_ELEVATION_DEG,
        limit: int = 12,
        now: datetime | None = None,
    ) -> tuple[SatellitePass, ...]:
        elements = self.tles.parse(self.tles.text())
        if not elements:
            return ()
        timescale = load.timescale()
        start = timescale.from_datetime(_as_utc(now))
        finish = start + hours / 24
        observer = wgs84.latlon(
            location.latitude, location.longitude, location.elevation_m
        )
        results: list[SatellitePass] = []
        for satellite in SATELLITES:
            lines = elements.get(satellite.norad)
            if lines is None:
                continue
            spacecraft = EarthSatellite(lines[0], lines[1], satellite.name, timescale)
            events, codes = spacecraft.find_events(
                observer, start, finish, altitude_degrees=min_elevation
            )
            rising: object | None = None
            highest: object | None = None
            for event_time, code in zip(events, codes):
                if code == 0:
                    rising, highest = event_time, None
                elif code == 1 and rising is not None:
                    highest = event_time
                elif code == 2 and rising is not None and highest is not None:
                    elevation, _, _ = (spacecraft - observer).at(highest).altaz()
                    results.append(
                        SatellitePass(
                            name=satellite.name,
                            frequency_mhz=satellite.frequency_mhz,
                            aos=_as_utc(rising.utc_datetime()),
                            peak=_as_utc(highest.utc_datetime()),
                            los=_as_utc(event_time.utc_datetime()),
                            max_elevation=float(elevation.degrees),
                            doppler_hz=_doppler_hz(
                                spacecraft,
                                observer,
                                highest,
                                satellite.frequency_mhz,
                            ),
                        )
                    )
                    rising = highest = None
        results.sort(key=lambda item: item.aos)
        return tuple(results[:limit])


def _doppler_hz(spacecraft, observer, moment, frequency_mhz: float) -> float:
    """Approximate received Doppler shift from the satellite's range rate."""
    relative = (spacecraft - observer).at(moment)
    velocity = np.asarray(relative.velocity.km_per_s, dtype=float)
    position = np.asarray(relative.position.km, dtype=float)
    distance = float(np.linalg.norm(position))
    if distance == 0:
        return 0.0
    range_rate_km_s = float(np.dot(velocity, position) / distance)
    return -range_rate_km_s * 1_000 / C_LIGHT_KM_S * frequency_mhz * 1_000_000
