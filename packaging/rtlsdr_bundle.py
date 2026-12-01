"""Locate and stage librtlsdr for the Linux PyInstaller build.

The AppImage must carry the RTL-SDR stack itself: a host without librtlsdr
installed must still be able to start ghosdr and see a dongle. pyrtlsdr loads
``librtlsdr.so`` from LD_LIBRARY_PATH, so the staged file uses that name even
when the build host ships a versioned library such as ``librtlsdr.so.0``.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import shutil
import subprocess
from pathlib import Path

_SEARCH_DIRS = (
    "/lib64",
    "/usr/lib64",
    "/lib/x86_64-linux-gnu",
    "/usr/lib/x86_64-linux-gnu",
    "/lib",
    "/usr/lib",
)

_REQUIRED_RTLSDR_SYMBOLS = (
    "rtlsdr_open",
    "rtlsdr_close",
    "rtlsdr_get_device_count",
    "rtlsdr_get_device_name",
    "rtlsdr_read_sync",
    "rtlsdr_set_center_freq",
    "rtlsdr_set_sample_rate",
)


def _ldconfig_libraries() -> dict[str, str]:
    try:
        result = subprocess.run(
            ["ldconfig", "-p"], capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        return {}
    libraries: dict[str, str] = {}
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) >= 4 and "x86-64" in line:
            libraries.setdefault(fields[0], fields[-1])
    return libraries


def _resolve(found: str, libraries: dict[str, str]) -> str:
    """Turn a soname from find_library() into an absolute path."""
    path = Path(found)
    if path.is_absolute():
        return found
    if found in libraries:
        return libraries[found]
    for directory in _SEARCH_DIRS:
        candidate = Path(directory) / found
        if candidate.is_file():
            return str(candidate)
    return found


def _find(name: str, override: str) -> str | None:
    configured = os.environ.get(override)
    if configured:
        return configured
    libraries = _ldconfig_libraries()
    for soname, path in libraries.items():
        if soname.startswith(f"lib{name}.so"):
            return path
    found = ctypes.util.find_library(name)
    if found and not found.startswith("-l"):
        resolved = _resolve(found, libraries)
        if Path(resolved).is_file():
            return resolved
    for directory in _SEARCH_DIRS:
        for candidate in sorted(Path(directory).glob(f"lib{name}.so*")):
            if candidate.is_file():
                return str(candidate)
    return None


def _validate(path: Path, label: str, symbols: tuple[str, ...]) -> None:
    if not path.is_file():
        raise RuntimeError(f"{label} not found at {path}")
    with path.open("rb") as handle:
        header = handle.read(20)
    if header[:4] != b"\x7fELF" or header[4] != 2:
        raise RuntimeError(f"{label} at {path} is not a 64-bit ELF library")
    try:
        library = ctypes.CDLL(str(path))
    except OSError as error:
        raise RuntimeError(f"cannot load {label} at {path}: {error}") from error
    missing = [symbol for symbol in symbols if not hasattr(library, symbol)]
    if missing:
        raise RuntimeError(
            f"{label} at {path} is missing required symbols: {', '.join(missing)}"
        )


def collect(stage: Path) -> list[tuple[str, str]]:
    """Stage the RTL-SDR libraries and return PyInstaller ``binaries`` entries."""
    rtl = _find("rtlsdr", "GHOSDR_RTLSDR_LIBRARY")
    if rtl is None:
        raise RuntimeError(
            "librtlsdr not found on the build host; install the rtl-sdr "
            "development package or set GHOSDR_RTLSDR_LIBRARY"
        )
    usb = _find("usb-1.0", "GHOSDR_LIBUSB_LIBRARY")
    if usb is None:
        raise RuntimeError(
            "libusb-1.0 not found on the build host; install libusb-1.0-0 "
            "or set GHOSDR_LIBUSB_LIBRARY"
        )

    rtl_path = Path(rtl).resolve()
    usb_path = Path(usb).resolve()
    _validate(rtl_path, "librtlsdr", _REQUIRED_RTLSDR_SYMBOLS)
    _validate(usb_path, "libusb-1.0", ("libusb_init",))

    stage.mkdir(parents=True, exist_ok=True)
    staged_rtl = stage / "librtlsdr.so"
    staged_usb = stage / "libusb-1.0.so.0"
    shutil.copy2(rtl_path, staged_rtl)
    shutil.copy2(usb_path, staged_usb)
    staged_rtl.chmod(0o755)
    staged_usb.chmod(0o755)
    return [(str(staged_rtl), "."), (str(staged_usb), ".")]
