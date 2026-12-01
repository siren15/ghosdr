import sys
from unittest.mock import patch

from ghosdr.device import _compat


def test_driver_candidates_prioritise_override_bundle_and_ld_library_path(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("GHOSDR_RTLSDR_LIBRARY", str(tmp_path / "custom.so"))
    monkeypatch.setenv("LD_LIBRARY_PATH", str(tmp_path / "libs"))

    with patch.object(sys, "_MEIPASS", str(tmp_path / "bundle"), create=True):
        assert _compat._driver_candidates() == [
            str(tmp_path / "custom.so"),
            str(tmp_path / "bundle" / "librtlsdr.so"),
            str(tmp_path / "bundle" / "lib" / "librtlsdr.so"),
            str(tmp_path / "libs" / "librtlsdr.so"),
        ]


def test_bundled_driver_uses_first_existing_candidate(tmp_path, monkeypatch):
    monkeypatch.delenv("GHOSDR_RTLSDR_LIBRARY", raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", str(tmp_path / "libs"))
    bundled = tmp_path / "libs" / "librtlsdr.so"
    bundled.parent.mkdir()
    bundled.touch()

    with patch.object(sys, "_MEIPASS", str(tmp_path / "bundle"), create=True):
        assert _compat._bundled_driver() == str(bundled)


def test_rtlsdr_library_names_are_recognised():
    for name in (
        "librtlsdr.so",
        "rtlsdr/librtlsdr.so",
        "../librtlsdr.so.0",
        "librtlsdr.so.2.0.1",
        "rtlsdr.dll",
    ):
        assert _compat._DRIVER_NAME.search(name)

    assert not _compat._DRIVER_NAME.search("libusb-1.0.so.0")


def test_linux_ignores_pyrtlsdrlib():
    if sys.platform.startswith("linux"):
        assert sys.modules.get("pyrtlsdrlib") is None
