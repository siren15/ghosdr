"""rtlsdr import shim for librtlsdr builds lacking optional APIs."""

from __future__ import annotations

import ctypes
import os
import re
import sys
from pathlib import Path

# pyrtlsdr requires these unconditionally; distro osmocom builds omit them.
_MISSING_APIS = {
    "rtlsdr_set_dithering",
    "rtlsdr_set_gpio_output",
    "rtlsdr_set_gpio_input",
    "rtlsdr_set_gpio_bit",
    "rtlsdr_get_gpio_bit",
    "rtlsdr_set_gpio_byte",
    "rtlsdr_get_gpio_byte",
    "rtlsdr_set_gpio_status",
}

# Every library name pyrtlsdr may try while looking for the RTL-SDR driver.
_DRIVER_NAME = re.compile(
    r"(?:^|/)(?:librtlsdr|rtlsdr)\.(?:so(?:\.\d+)*|dll|dylib)$"
)

# Enough of libusb's ABI to reject an unrelated file before librtlsdr links to it.
_REQUIRED_LIBUSB_SYMBOLS = (
    "libusb_init",
    "libusb_exit",
    "libusb_control_transfer",
    "libusb_bulk_transfer",
)


def _preload_libusb() -> None:
    """Load a chosen host libusb before librtlsdr resolves its dependency.

    The AppImage normally uses its bundled libusb. Setting
    ``GHOSDR_LIBUSB_LIBRARY`` to a host libusb is a diagnostic/workaround for
    native crashes: loading it into the global namespace first makes the
    dynamic loader reuse it for librtlsdr's ``libusb-1.0.so.0`` dependency.
    """
    if not sys.platform.startswith("linux"):
        return
    path = os.environ.get("GHOSDR_LIBUSB_LIBRARY")
    if not path:
        return
    try:
        library = ctypes.CDLL(path, mode=ctypes.RTLD_GLOBAL)
    except OSError as error:
        raise RuntimeError(f"cannot load libusb from {path}: {error}") from error
    missing = [
        symbol
        for symbol in _REQUIRED_LIBUSB_SYMBOLS
        if not hasattr(library, symbol)
    ]
    if missing:
        raise RuntimeError(
            f"{path} is not a usable libusb; missing symbols: {', '.join(missing)}"
        )


def _driver_candidates() -> list[str]:
    """Paths that should win over pyrtlsdr's host-library discovery."""
    candidates: list[str] = []
    override = os.environ.get("GHOSDR_RTLSDR_LIBRARY")
    if override:
        candidates.append(override)
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        candidates.extend(
            [
                str(Path(bundle) / "librtlsdr.so"),
                str(Path(bundle) / "lib" / "librtlsdr.so"),
            ]
        )
    for directory in os.environ.get("LD_LIBRARY_PATH", "").split(os.pathsep):
        if directory:
            candidates.append(str(Path(directory) / "librtlsdr.so"))
    return candidates


def _bundled_driver() -> str | None:
    """Return the packaged librtlsdr to load, or None to use pyrtlsdr's lookup."""
    if not sys.platform.startswith("linux"):
        return None
    return next((p for p in _driver_candidates() if Path(p).is_file()), None)


class _CompatCDLL(ctypes.CDLL):
    def __getattr__(self, name: str):
        if name in _MISSING_APIS:
            noop = ctypes.CFUNCTYPE(ctypes.c_int)(lambda *args: 0)
            noop.restype = ctypes.c_int
            return noop
        return super().__getattr__(name)


def _patch_linux_rtlsdr(module) -> None:
    """Keep pyrtlsdr from closing the dongle after a failed Linux USB call.

    pyrtlsdr calls ``close()`` whenever a native call returns a negative value.
    After ``LIBUSB_ERROR_PIPE`` (-9), librtlsdr's close path can segfault while
    deinitialising the tuner or tearing down libusb. ghosdr owns the device
    lifecycle, so make pyrtlsdr's close logical-only and retry transient tune
    failures. ``close_device`` performs the real close when it is safe.
    """
    if not sys.platform.startswith("linux"):
        return
    native = module.librtlsdr
    libusb_error = getattr(module, "LibUSBError", None)
    if libusb_error is None:
        libusb_error = module.rtlsdr.LibUSBError

    def set_center_freq(self, freq) -> None:
        freq = int(freq)
        result = native.rtlsdr_set_center_freq(self.dev_p, freq)
        if result < 0:
            raise libusb_error(
                result, f"Could not set center_freq to {freq} Hz"
            )

    def close(self) -> None:
        # Never call librtlsdr_close from pyrtlsdr. Its close path can crash
        # after a USB pipe error; SampleStream closes explicitly when safe.
        self.device_opened = False

    module.RtlSdr.set_center_freq = set_center_freq
    module.RtlSdr.close = close
    # ``center_freq`` is a property whose fset was bound when the class was
    # created, so replacing the method alone does not affect attribute writes.
    module.RtlSdr.center_freq = module.RtlSdr.fc = property(
        module.RtlSdr.get_center_freq,
        set_center_freq,
        doc="int: Get/Set the center frequency of the device (in Hz)",
    )


def close_device(sdr) -> None:
    """Close an RTL-SDR, bypassing pyrtlsdr's monkeypatched Linux close."""
    if not sys.platform.startswith("linux"):
        sdr.close()
        return
    if not hasattr(sdr, "device_opened"):
        # Not a pyrtlsdr instance (for example a test double).
        sdr.close()
        return
    if not sdr.device_opened:
        return
    rtlsdr.librtlsdr.rtlsdr_close(sdr.dev_p)
    sdr.device_opened = False


def _load_rtlsdr():
    original = ctypes.CDLL
    driver = _bundled_driver()
    if sys.platform.startswith("linux"):
        # pyrtlsdrlib is a Windows-only dependency. Its Linux wheel has not
        # been validated with a dongle, and pyrtlsdr tries its loader first.
        sys.modules["pyrtlsdrlib"] = None
    _preload_libusb()

    class _LoaderCDLL(_CompatCDLL):
        def __init__(
            self,
            name: str | bytes,
            mode: int = ctypes.DEFAULT_MODE,
            handle: int | None = None,
            use_errno: bool = False,
            use_last_error: bool = False,
            winmode: int | None = None,
        ) -> None:
            if driver and isinstance(name, str) and _DRIVER_NAME.search(name):
                name = driver
            if sys.platform == "win32":
                super().__init__(
                    name,
                    mode=mode,
                    handle=handle,
                    use_errno=use_errno,
                    use_last_error=use_last_error,
                    winmode=0 if winmode is None else winmode,
                )
            else:
                super().__init__(
                    name,
                    mode=mode,
                    handle=handle,
                    use_errno=use_errno,
                    use_last_error=use_last_error,
                )

    ctypes.CDLL = _LoaderCDLL
    try:
        import rtlsdr
    finally:
        ctypes.CDLL = original
    _patch_linux_rtlsdr(rtlsdr)
    return rtlsdr


rtlsdr = _load_rtlsdr()
RtlSdr = rtlsdr.RtlSdr
