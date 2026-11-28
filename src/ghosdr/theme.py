"""Persisted light/dark preference for the dashboard."""

from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULT_PATH = Path(
    os.getenv("GHOSDR_THEME", str(Path.home() / ".ghosdr" / "theme.json"))
)


class ThemeStore:
    """Store an explicit theme choice, or ``None`` to follow the OS."""

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path) if path is not None else DEFAULT_PATH

    def get(self) -> bool | None:
        try:
            dark = json.loads(self._path.read_text()).get("dark")
        except (OSError, ValueError, AttributeError):
            return None
        return dark if isinstance(dark, bool) else None

    def set(self, dark: bool | None) -> bool | None:
        if dark is None:
            self._path.unlink(missing_ok=True)
            return None
        value = bool(dark)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps({"dark": value}, indent=2))
        return value
