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


def _load_rtlsdr():
    original = ctypes.CDLL
    driver = _bundled_driver()
    if sys.platform.startswith("linux"):
        # pyrtlsdrlib is a Windows-only dependency. Its Linux wheel has not
        # been validated with a dongle, and pyrtlsdr tries its loader first.
        sys.modules["pyrtlsdrlib"] = None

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
    return rtlsdr


rtlsdr = _load_rtlsdr()
RtlSdr = rtlsdr.RtlSdr
