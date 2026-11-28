import asyncio
import importlib
from pathlib import Path
from types import SimpleNamespace

from ghosdr.theme import ThemeStore

main = importlib.import_module("ghosdr.main")


def test_theme_store_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "theme.json"
    store = ThemeStore(path)

    assert store.get() is None
    assert store.set(True) is True
    assert ThemeStore(path).get() is True
    assert store.set(False) is False
    assert ThemeStore(path).get() is False


def test_theme_store_ignores_invalid_payload(tmp_path: Path) -> None:
    path = tmp_path / "theme.json"
    path.write_text('{"dark": "yes"}')
    store = ThemeStore(path)

    assert store.get() is None

    path.write_text("not json")

    assert store.get() is None


def test_theme_store_none_clears_saved_preference(tmp_path: Path) -> None:
    path = tmp_path / "theme.json"
    store = ThemeStore(path)
    store.set(True)

    assert store.set(None) is None
    assert not path.exists()
    assert store.get() is None


def test_theme_endpoint_persists_and_updates_dark_mode(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "theme.json")
    mode = SimpleNamespace(value=None)
    original_store, original_mode = main._theme, main._theme_mode
    main._theme, main._theme_mode = store, mode
    try:
        result = asyncio.run(main.set_theme_preference(True))
    finally:
        main._theme, main._theme_mode = original_store, original_mode

    assert result == {"dark": True}
    assert store.get() is True
    assert mode.value is True
