from ghosdr.bookmarks import Bookmark, BookmarkStore
from ghosdr.main import _band_for


def test_bookmark_store_persists_mode(tmp_path) -> None:
    path = tmp_path / "bookmarks.json"
    store = BookmarkStore(path)
    store.add(1090.0, mode="FM")
    store.add(101.1, mode="AM")
    store.add(1090.0, mode="FM")

    reloaded = BookmarkStore(path)
    assert reloaded.items == (Bookmark(1090.0, "", "FM"), Bookmark(101.1, "", "AM"))

    reloaded.remove(0)
    assert BookmarkStore(path).items == (Bookmark(101.1, "", "AM"),)


def test_band_lookup() -> None:
    assert _band_for(1090.0) == "ADS-B 1080–1100"
    assert _band_for(100.0) == "FM 88–108"
    assert _band_for(2000.0) is None
