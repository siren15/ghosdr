"""PyInstaller spec shared by the Linux AppImage and Windows portable builds."""

import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, copy_metadata

ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / "src"
ASSETS = SRC / "ghosdr"
WINDOWS = os.name == "nt"

datas = []
binaries = []
hiddenimports = []

# Packages with static files or dynamic imports that PyInstaller cannot infer
# reliably from the entry point. PySide6 is deliberately included on both
# platforms so pywebview uses the bundled Qt backend instead of WebView2.
packages = [
    "fastapi",
    "nicegui",
    "plotly",
    "pymodes",
    "PySide6",
    "qtpy",
    "rtlsdr",
    "skyfield",
    "socketio",
    "sounddevice",
    "starlette",
    "truststore",
    "uvicorn",
    "webview",
]
if WINDOWS:
    packages.append("pyrtlsdrlib")
else:
    # Bundle librtlsdr and libusb so the AppImage never depends on a host
    # RTL-SDR install. pyrtlsdrlib stays Windows-only: its Linux build has not
    # been validated against a dongle.
    sys.path.insert(0, str(ROOT / "packaging"))
    from rtlsdr_bundle import collect as collect_rtlsdr

    binaries.extend(collect_rtlsdr(ROOT / "build" / "rtlsdr-bundle"))

for package in packages:
    package_datas, package_binaries, package_hiddenimports = collect_all(package)
    datas.extend(package_datas)
    binaries.extend(package_binaries)
    hiddenimports.extend(package_hiddenimports)

# Several runtime packages call importlib.metadata.version() at import time.
for distribution in ["nicegui", "plotly", "pyModeS", "pyrtlsdr", "pywebview"]:
    datas.extend(copy_metadata(distribution))
if WINDOWS:
    datas.extend(copy_metadata("pyrtlsdrlib"))

# NiceGUI custom components read these files with Path(__file__).parent.
for asset in sorted(ASSETS.glob("*")):
    if asset.suffix in {".css", ".js"}:
        datas.append((str(asset), "ghosdr"))

icon = ROOT / "packaging" / "ghosdr.ico"
icon_arg = str(icon) if icon.is_file() else None

analysis = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(SRC), str(ROOT / "packaging")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "IPython", "jupyter"],
    noarchive=False,
)

# PyInstaller collects these from the build host, but they belong to the
# runtime system's graphics/font/C++ ABI stack. Copies bundled by an older
# Ubuntu runner break newer desktops (CXXABI_1.3.15 for DRI drivers,
# fontconfig's xsi:nil rules, GBM/KMS), so let the host provide them instead.
HOST_LIBRARIES = {
    "libfontconfig.so.1",
    "libfreetype.so.6",
    "libgbm.so.1",
    "libgcc_s.so.1",
    "libstdc++.so.6",
}
analysis.binaries = [
    binary for binary in analysis.binaries if Path(binary[0]).name not in HOST_LIBRARIES
]

if WINDOWS:
    # PySide6 wheels ship QML build leftovers with very deep paths. They are
    # not used by the QtWebEngineWidgets backend, but they exceed the Windows
    # MAX_PATH limit when the portable ZIP is extracted into a normal folder.
    sys.path.insert(0, str(ROOT / "packaging"))
    from qt_bundle import prune_entries

    before = len(analysis.datas) + len(analysis.binaries)
    analysis.datas = prune_entries(analysis.datas)
    analysis.binaries = prune_entries(analysis.binaries)
    removed = before - (len(analysis.datas) + len(analysis.binaries))
    print(f"Pruned {removed} unneeded PySide6 files for Windows path limits")

pyz = PYZ(analysis.pure)

exe = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="ghosdr",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=icon_arg,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    analysis.binaries,
    analysis.zipfiles,
    analysis.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="ghosdr",
)
