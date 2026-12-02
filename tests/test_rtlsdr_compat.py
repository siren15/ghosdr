import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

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


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="Linux-only discovery path"
)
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


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="Linux-only preload path"
)
def test_libusb_override_preloads_into_global_namespace(monkeypatch):
    library = SimpleNamespace(
        libusb_init=1,
        libusb_exit=1,
        libusb_control_transfer=1,
        libusb_bulk_transfer=1,
    )
    monkeypatch.setenv("GHOSDR_LIBUSB_LIBRARY", "/tmp/libusb-1.0.so.0")
    with patch.object(_compat.ctypes, "CDLL", return_value=library) as cdll:
        _compat._preload_libusb()

    cdll.assert_called_once_with(
        "/tmp/libusb-1.0.so.0", mode=_compat.ctypes.RTLD_GLOBAL
    )


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="Linux-only preload path"
)
def test_libusb_override_rejects_unrelated_library(monkeypatch):
    monkeypatch.setenv("GHOSDR_LIBUSB_LIBRARY", "/tmp/not-libusb.so")
    with (
        patch.object(_compat.ctypes, "CDLL", return_value=SimpleNamespace()),
        pytest.raises(RuntimeError, match="missing symbols"),
    ):
        _compat._preload_libusb()


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="Linux-only workaround"
)
def test_tune_failure_does_not_auto_close():
    class LibUSBError(IOError):
        def __init__(self, errno, msg=""):
            self.errno = errno
            self.msg = msg

    class Native:
        def __init__(self):
            self.calls = []

        def rtlsdr_set_center_freq(self, dev_p, freq):
            self.calls.append((dev_p, freq))
            return -9

    class RtlSdr:
        device_opened = True

        def __init__(self):
            self.dev_p = "device"
            self.closed = False

        def get_center_freq(self):
            return 0

        def close(self):
            self.closed = True

    module = SimpleNamespace(
        librtlsdr=Native(), RtlSdr=RtlSdr, LibUSBError=LibUSBError
    )
    _compat._patch_linux_rtlsdr(module)

    assert RtlSdr.center_freq.fset is RtlSdr.set_center_freq
    assert RtlSdr.fc.fset is RtlSdr.set_center_freq

    sdr = RtlSdr()
    with pytest.raises(LibUSBError) as raised:
        sdr.center_freq = 100_000_000

    assert raised.value.errno == -9
    assert module.librtlsdr.calls == [("device", 100_000_000)]
    assert sdr.closed is False
    assert sdr.device_opened is True


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="Linux-only workaround"
)
def test_pyrtlsdr_close_is_logical_only():
    sdr = _compat.RtlSdr.__new__(_compat.RtlSdr)
    sdr.device_opened = True

    sdr.close()

    assert sdr.device_opened is False


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="Linux-only workaround"
)
def test_linux_center_freq_property_avoids_native_close(monkeypatch):
    import rtlsdr.rtlsdr as native_rtlsdr

    closed = []
    monkeypatch.setattr(
        native_rtlsdr.librtlsdr,
        "rtlsdr_set_center_freq",
        lambda dev_p, freq: -9,
    )
    monkeypatch.setattr(
        native_rtlsdr.librtlsdr,
        "rtlsdr_close",
        lambda dev_p: closed.append(dev_p),
    )

    sdr = _compat.RtlSdr.__new__(_compat.RtlSdr)
    sdr.dev_p = "device"
    sdr.device_opened = True

    with pytest.raises(OSError) as raised:
        sdr.center_freq = 100_000_000

    assert raised.value.errno == -9
    assert closed == []
    assert sdr.device_opened is True


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="Linux-only native close path"
)
def test_close_device_uses_native_close(monkeypatch):
    class Native:
        def __init__(self):
            self.closed = []

        def rtlsdr_close(self, dev_p):
            self.closed.append(dev_p)

    sdr = SimpleNamespace(device_opened=True, dev_p="device")
    module = SimpleNamespace(librtlsdr=Native())
    monkeypatch.setattr(_compat, "rtlsdr", module)

    _compat.close_device(sdr)

    assert module.librtlsdr.closed == ["device"]
    assert sdr.device_opened is False


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="Linux-only native close path"
)
def test_close_device_skips_unopened_device(monkeypatch):
    class Native:
        def __init__(self):
            self.calls = 0

        def rtlsdr_close(self, dev_p):
            self.calls += 1

    sdr = SimpleNamespace(device_opened=False, dev_p="device")
    module = SimpleNamespace(librtlsdr=Native())
    monkeypatch.setattr(_compat, "rtlsdr", module)

    _compat.close_device(sdr)

    assert module.librtlsdr.calls == 0


def test_close_device_falls_back_for_non_pyrtlsdr(monkeypatch):
    class Sdr:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    sdr = Sdr()
    monkeypatch.setattr(_compat, "rtlsdr", SimpleNamespace())

    _compat.close_device(sdr)

    assert sdr.closed is True
