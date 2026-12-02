"""Windows USB driver helpers for RTL-SDR dongles.

Windows needs a WinUSB-compatible driver bound to the dongle before libusb can
open it. Without one, librtlsdr still enumerates the device but every open
fails with ``LIBUSB_ERROR_NOT_FOUND`` (-5). ghosdr bundles a driver installer
and launches it elevated so users do not have to fetch Zadig themselves.

``wdi-simple.exe`` (libwdi) is used for a silent install when the build
provides it. Otherwise the bundled Zadig executable is launched with an INI
that preselects WinUSB and closes on success.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

RTL_VID = 0x0BDA
RTL_PID = 0x2838
RTL_INTERFACE = 0

_LIBUSB_ERROR_NOT_FOUND = -5
_INSTALL_TIMEOUT_MS = 120_000
_ZADIG_URL = "https://zadig.akeo.ie/"

# wdi-simple options: WinUSB (type 0) for interface 0 of the RTL-SDR dongle.
_WDI_ARGUMENTS = (
    '--name "RTL-SDR" --manufacturer "Realtek" '
    f"--vid 0x{RTL_VID:04x} --pid 0x{RTL_PID:04x} --iid {RTL_INTERFACE} "
    "--type 0 --silent --timeout 120000"
)

_ZADIG_INI = """\
[general]
  exit_on_success = true
  log_level = 1

[device]
  list_all = true
  include_hubs = false
  trim_whitespaces = true

[driver]
  default_driver = 0
"""


def _is_windows() -> bool:
    return sys.platform == "win32"


def is_missing_driver(error: Exception) -> bool:
    """Whether ``error`` means the dongle is present but has no USB driver.

    ``LIBUSB_ERROR_NOT_FOUND`` while librtlsdr still reports a device is the
    signature of an unbound interface. A plain "not found" with no enumerated
    device is just an unplugged or absent dongle.
    """
    if not _is_windows():
        return False
    if getattr(error, "errno", None) != _LIBUSB_ERROR_NOT_FOUND:
        return False
    from . import _compat

    try:
        return int(_compat.rtlsdr.librtlsdr.rtlsdr_get_device_count()) > 0
    except Exception:  # noqa: BLE001 - device count is best-effort
        return False


def _search_directories() -> list[Path]:
    directories: list[Path] = []
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        directories.extend([Path(bundle), Path(bundle) / "driver"])
    executable_dir = Path(sys.executable).resolve().parent
    directories.extend([executable_dir, executable_dir / "driver"])
    directories.append(Path(__file__).resolve().parent)
    return directories


def find_helper() -> Path | None:
    """Locate a bundled driver helper, preferring the silent libwdi build."""
    override = os.environ.get("GHOSDR_WDI_HELPER")
    if override:
        candidate = Path(override)
        if candidate.is_file():
            return candidate
    for name in ("wdi-simple.exe", "zadig.exe"):
        for directory in _search_directories():
            candidate = directory / name
            if candidate.is_file():
                return candidate
    return None


def install_driver() -> str:
    """Launch the bundled driver installer elevated.

    Returns ``"silent"`` when a silent install was started and waited for, or
    ``"interactive"`` when Zadig was opened for the user to finish.
    """
    if not _is_windows():
        raise OSError("USB driver installation is only needed on Windows")
    helper = find_helper()
    if helper is None:
        raise FileNotFoundError(
            "No bundled USB driver installer was found. Install WinUSB with "
            f"Zadig from {_ZADIG_URL} and select "
            "'Bulk-In, Interface (Interface 0)'."
        )
    if helper.name.lower() == "wdi-simple.exe":
        _run_elevated(helper, _WDI_ARGUMENTS, wait=True)
        return "silent"
    zadig = _stage_zadig(helper)
    _run_elevated(zadig, "", wait=False)
    return "interactive"


def driver_help() -> str:
    """One-line guidance shown when the driver is missing."""
    return (
        "RTL-SDR found but it needs the WinUSB driver. Click 'Install USB "
        "driver', then choose 'Bulk-In, Interface (Interface 0)' and WinUSB "
        "in the window that opens."
    )


def _stage_zadig(helper: Path) -> Path:
    """Copy Zadig somewhere writable and drop a configuration file next to it."""
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    target_dir = Path(base) / "ghosdr" / "driver"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "zadig.exe"
    if not target.is_file() or target.stat().st_size != helper.stat().st_size:
        shutil.copy2(helper, target)
    (target_dir / "zadig.ini").write_text(_ZADIG_INI, encoding="utf-8")
    return target


def _run_elevated(path: Path, parameters: str, *, wait: bool) -> None:
    import ctypes
    from ctypes import wintypes

    class _ShellExecuteInfoW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", ctypes.c_ulong),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIcon", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_ShellExecuteInfoW)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    info = _ShellExecuteInfoW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x40  # SEE_MASK_NOCLOSEPROCESS
    info.lpVerb = "runas"
    info.lpFile = str(path)
    info.lpParameters = parameters or None
    info.lpDirectory = str(path.parent)
    info.nShow = 1

    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.get_last_error()
        if error == 1223:  # ERROR_CANCELLED (user declined the UAC prompt)
            raise OSError("Driver installation was cancelled")
        raise OSError(error, "Could not start the driver installer")

    if wait and info.hProcess:
        try:
            kernel32.WaitForSingleObject(info.hProcess, _INSTALL_TIMEOUT_MS)
        finally:
            kernel32.CloseHandle(info.hProcess)
