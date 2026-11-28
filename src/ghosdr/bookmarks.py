"""Persisted spectrum frequency bookmarks."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path(
    os.getenv("GHOSDR_BOOKMARKS", str(Path.home() / ".ghosdr" / "bookmarks.json"))
)


@dataclass(frozen=True)
class Bookmark:
    frequency_mhz: float
    label: str = ""
    mode: str = "FM"


class BookmarkStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path) if path is not None else DEFAULT_PATH
        self._items: list[Bookmark] = []
        self._load()

    @property
    def items(self) -> tuple[Bookmark, ...]:
        return tuple(self._items)

    def add(
        self, frequency_mhz: float, label: str = "", mode: str = "FM"
    ) -> Bookmark:
        bookmark = Bookmark(
            round(float(frequency_mhz), 6), label.strip(), mode.upper()
        )
        for index, existing in enumerate(self._items):
            if existing.frequency_mhz != bookmark.frequency_mhz:
                continue
            if existing.mode != bookmark.mode or (
                bookmark.label and existing.label != bookmark.label
            ):
                self._items[index] = bookmark
                self._save()
            return self._items[index]
        self._items.append(bookmark)
        self._save()
        return bookmark

    def remove(self, index: int) -> None:
        if 0 <= index < len(self._items):
            self._items.pop(index)
            self._save()

    def _load(self) -> None:
        try:
            raw = json.loads(self._path.read_text())
        except (OSError, ValueError):
            return
        for entry in raw:
            try:
                self._items.append(
                    Bookmark(
                        round(float(entry["frequency_mhz"]), 6),
                        str(entry.get("label", "")),
                        str(entry.get("mode", "FM")).upper(),
                    )
                )
            except (KeyError, TypeError, ValueError):
                continue

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = [
            {
                "frequency_mhz": item.frequency_mhz,
                "label": item.label,
                "mode": item.mode,
            }
            for item in self._items
        ]
        self._path.write_text(json.dumps(payload, indent=2))
