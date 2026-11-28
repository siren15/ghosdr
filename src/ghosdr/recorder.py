"""Local audio and IQ recordings for replay and bug reports."""

from __future__ import annotations

import os
import re
import time
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ghosdr.audio import AUDIO_RATE
from ghosdr.device.stream import SAMPLE_RATE

DEFAULT_DIR = Path(os.getenv("GHOSDR_RECORDINGS", str(Path.home() / ".ghosdr" / "recordings")))
_DURATION = re.compile(r"_(\d+)s\.[^.]+$")


@dataclass(frozen=True)
class Recording:
    name: str
    kind: str
    duration_s: int
    size_bytes: int


class Recorder:
    def __init__(self, path: str | Path | None = None) -> None:
        self._dir = Path(path) if path is not None else DEFAULT_DIR
        self._dir.mkdir(parents=True, exist_ok=True)

    def path(self, name: str) -> Path | None:
        candidate = self._dir / name
        if candidate.parent != self._dir or not candidate.is_file():
            return None
        return candidate

    def delete(self, name: str) -> bool:
        """Remove one saved recording. Return False if it is missing or locked."""
        path = self.path(name)
        if path is None:
            return False
        try:
            path.unlink()
        except OSError:
            return False
        return True

    def items(self) -> tuple[Recording, ...]:
        items = []
        for path in sorted(self._dir.iterdir(), reverse=True):
            if not path.is_file():
                continue
            match = _DURATION.search(path.name)
            items.append(
                Recording(
                    name=path.name,
                    kind="audio" if path.suffix == ".wav" else "iq",
                    duration_s=int(match.group(1)) if match else 0,
                    size_bytes=path.stat().st_size,
                )
            )
        return tuple(items)

    def save_audio(
        self, pcm: bytes, frequency_mhz: float, mode: str, duration_s: int
    ) -> Recording:
        name = f"{_timestamp()}_{frequency_mhz:.6f}_{mode}_audio_{duration_s}s.wav"
        path = self._dir / name
        samples = np.frombuffer(pcm, dtype=np.float32)
        pcm16 = (np.clip(samples, -1, 1) * 32767).astype("<i2")
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(AUDIO_RATE)
            handle.writeframes(pcm16.tobytes())
        return self._recording(path, "audio", duration_s)

    def save_iq(
        self, blocks: list[np.ndarray], frequency_mhz: float, duration_s: int
    ) -> Recording:
        name = f"{_timestamp()}_{frequency_mhz:.6f}_iq_{duration_s}s.npy"
        path = self._dir / name
        samples = np.concatenate(blocks).astype(np.complex64)
        np.save(path, samples)
        actual_duration = round(len(samples) / SAMPLE_RATE)
        return self._recording(path, "iq", actual_duration)

    def _recording(self, path: Path, kind: str, duration_s: int) -> Recording:
        return Recording(path.name, kind, duration_s, path.stat().st_size)


def _timestamp() -> str:
    return time.strftime("%Y%m%dT%H%M%S", time.gmtime())
