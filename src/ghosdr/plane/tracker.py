"""Stateful live aircraft tracker fed by IQ blocks from the SDR."""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Any

import numpy as np
import pyModeS as pms

from .adsb import decode_adsb

if TYPE_CHECKING:
    from ghosdr.device.stream import SampleStream

_FIELDS = (
    "callsign",
    "altitude",
    "speed",
    "track",
    "vertical_rate",
    "latitude",
    "longitude",
)
_ALIASES = {"groundspeed": "speed"}


class AircraftTracker:
    """Merge ADS-B messages per ICAO and resolve CPR positions."""

    def __init__(self, stream: SampleStream, ttl: float = 60.0) -> None:
        self._stream = stream
        self._ttl = ttl
        self._pipe = pms.PipeDecoder()
        self._aircraft: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self.enabled = False

    def start(self) -> None:
        self._stream.add_listener(self.on_block)

    def stop(self) -> None:
        self._stream.remove_listener(self.on_block)

    def clear(self) -> None:
        with self._lock:
            self._aircraft.clear()
        self._pipe.reset()

    @property
    def aircraft(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(record) for record in self._aircraft.values()]

    def on_block(self, iq: np.ndarray) -> None:
        if not self.enabled:
            return
        self.feed(iq, self._stream.sample_rate, time.time())

    def feed(self, iq: np.ndarray, sample_rate: float, timestamp: float) -> None:
        """Decode one IQ block and merge its messages at `timestamp`."""
        with self._lock:
            for message in decode_adsb(iq, sample_rate):
                try:
                    decoded = self._pipe.decode(message["raw"], timestamp=timestamp)
                except (pms.DecodeError, ValueError, KeyError):
                    continue
                self._merge(message["icao"], decoded, timestamp)
            self._prune(timestamp)

    def _merge(self, icao: str, decoded: dict[str, Any], timestamp: float) -> None:
        record = self._aircraft.get(icao)
        if record is None:
            record = dict.fromkeys(_FIELDS)
            record["icao"] = icao
            self._aircraft[icao] = record

        for source, target in {**{key: key for key in _FIELDS}, **_ALIASES}.items():
            value = decoded.get(source)
            if value is None:
                continue
            if source == "callsign":
                value = str(value).strip()
            record[target] = value
        record["last_seen"] = timestamp

    def _prune(self, timestamp: float) -> None:
        stale = [
            icao
            for icao, record in self._aircraft.items()
            if timestamp - record["last_seen"] > self._ttl
        ]
        for icao in stale:
            self._aircraft.pop(icao, None)
