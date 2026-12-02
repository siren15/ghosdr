"""Prune PySide6 files that are useless in the Windows portable build.

PySide6 wheels contain QML build leftovers (``objects-Debug``,
``objects-RelWithDebInfo`` and ``*.cpp.o``) that are never loaded by the
QtWebEngineWidgets backend used by pywebview. Their deep paths push extracted
files past the Windows ``MAX_PATH`` limit, so Windows Explorer aborts with a
"path too long" error while unpacking the portable ZIP.

The filters here operate on PyInstaller TOC destination names, which are
relative to the bundled ``_internal`` directory.
"""

from __future__ import annotations

from pathlib import PurePosixPath

_DROP_DIR_PREFIXES = ("objects-Debug", "objects-RelWithDebInfo")
_DROP_SUFFIXES = frozenset(
    {
        ".a",
        ".cc",
        ".cpp",
        ".cxx",
        ".exp",
        ".h",
        ".hpp",
        ".idb",
        ".ilk",
        ".lib",
        ".o",
        ".obj",
        ".pdb",
        ".prl",
        ".pyi",
        ".tlog",
    }
)
_DEVELOPMENT_DIRS = frozenset({"doc", "include", "typesystems"})


def prune_entries(entries: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """Filter a PyInstaller TOC, keeping only runtime-needed PySide6 files."""
    return [entry for entry in entries if not is_unneeded_qt_path(entry[0])]


def is_unneeded_qt_path(dest_name: str) -> bool:
    """Return True when a collected PySide6 entry is not needed at runtime."""
    path = PurePosixPath(dest_name.replace("\\", "/"))
    parts = path.parts
    if "PySide6" not in parts:
        return False
    parts = parts[parts.index("PySide6") + 1 :]
    if "qml" in parts:
        return True
    if any(part.startswith(_DROP_DIR_PREFIXES) for part in parts):
        return True
    if path.suffix.lower() in _DROP_SUFFIXES:
        return True
    # Qt UI translations are not used; QtWebEngine's locale packs are.
    if "translations" in parts and "qtwebengine_locales" not in parts:
        return True
    return any(part in _DEVELOPMENT_DIRS for part in parts)
