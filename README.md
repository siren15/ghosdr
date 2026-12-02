# ghosdr

An SDR app for Windows and Linux: AM/FM radio, spectrum analysis, satellites, ham radio, RF analysis, and aircraft signals.

## Run

```sh
uv run ghosdr
```

The dashboard opens in its own resizable native window by default, with no fixed resolution. Set `GHOSDR_NATIVE=0` to use a browser instead; in browser mode the default URL is `http://127.0.0.1:8080`. `GHOSDR_PORT` still overrides the port in either mode.

The UI is a Warm stone desktop dashboard in light or dark mode: spectrum and waterfall on the left, tuning/scanning/gain/recordings/audio cards on the right, with Aircraft and Decode as separate panels. The theme button in the top bar switches between light and dark; the choice is saved in `~/.ghosdr/theme.json` and restored on startup. Delete that file, or set `GHOSDR_THEME` to another path, to follow the OS preference again.

Requires an RTL-SDR dongle. Windows uses `pyrtlsdrlib`; Linux uses `librtlsdr`, which detaches the DVB kernel driver itself. The Linux AppImage bundles `librtlsdr` and `libusb`, so no distro RTL-SDR package is needed at runtime. Distro builds missing optional pyrtlsdr APIs are handled by no-op shims. Set `GHOSDR_RTLSDR_LIBRARY` to an alternate `librtlsdr` path, or `GHOSDR_LIBUSB_LIBRARY` to a host `libusb-1.0.so.0`, if you need to override the bundled libraries.

## Downloads

CI packages both platforms on `v*` tags and attaches the artifacts to the matching GitHub release:

- **Linux:** `ghosdr-x86_64.AppImage` — an x86-64 AppImage built on Ubuntu 26.04 with Python, PySide6, the Python dependencies, and `librtlsdr`/libusb bundled. Host X11/OpenGL and `libudev` are still provided by the runtime system.
- **Windows:** `ghosdr-windows-x86_64-portable.zip` — extract the folder and run `ghosdr.exe`. PySide6 is bundled, so there is no WebView2 or Python-installation dependency. Keep `ghosdr.exe` beside `_internal`. If Windows has not bound a WinUSB driver to the dongle, the app shows an **Install USB driver** button that launches the bundled Zadig; pick `Bulk-In, Interface (Interface 0)` and WinUSB.
- `SHA256SUMS` contains checksums for both release artifacts.

AppImages still need the host's basic X11/OpenGL libraries and `libudev`. The build image is Ubuntu 26.04 (glibc 2.43), so runtime hosts need glibc 2.43 or newer; older distributions such as Ubuntu 22.04/24.04 are no longer supported. If FUSE is unavailable, run the AppImage with `--appimage-extract-and-run`. `pyrtlsdrlib` remains a Windows-only dependency: its Linux wheel could not be verified with a dongle here, so the bundled system `librtlsdr` is used on Linux instead.

If the Linux build crashes inside libusb when changing audio mode or reconnecting, try forcing the host libusb before the bundled copy:

```sh
GHOSDR_LIBUSB_LIBRARY=/usr/lib/x86_64-linux-gnu/libusb-1.0.so.0 ./ghosdr-x86_64.AppImage
```

Adjust the path to your distro's libusb. This is a diagnostic workaround; if it prevents the crash, include the host libusb version in your bug report.

For non-root RTL-SDR access on Linux, install your distro's udev rules (for example, `/etc/udev/rules.d/99-rtl-sdr.rules`):

```udev
SUBSYSTEM=="usb", ATTR{idVendor}=="0bda", ATTR{idProduct}=="2838", MODE="0664", GROUP="plugdev"
```

Then reload with `sudo udevadm control --reload-rules && sudo udevadm trigger`. An AppImage cannot install host udev rules for you.

## Build locally

```sh
# Linux: writes dist/ghosdr-x86_64.AppImage
bash scripts/build_appimage.sh
```

```powershell
# Windows: writes dist/ghosdr-windows-x86_64-portable.zip
pwsh scripts/build_windows.ps1
```

Both scripts use the `packaging` dependency group and PyInstaller's shared `packaging/ghosdr.spec`. Try `GHOSDR_NATIVE=0 uv run ghosdr` first if a packaged window fails to start; that distinguishes an SDR problem from a Qt/webview problem.

## Scope

- **Spectrum** — live FFT from the dongle, decimated in NumPy and rendered by a DPR-aware 2D canvas in the browser. The Spectrogram sweeps 24–1700 MHz with a tuned-frequency marker; uncheck **Sweep band** to hold a frequency. **Start here** chips tune curated beginner stops, set their audio mode, and explain what to hear. **Find signals** sweeps the selected band and lists ranked peaks to tune. **Band plan overlay** shades visible allocations on the spectrum. The signal meter shows relative dBFS/SNR with gain steps and overload hints. **Recordings** saves 30 s WAV audio or 10 s raw IQ in `~/.ghosdr/recordings`; WAV plays in-browser and IQ can replay into the spectrum without the dongle. **Save signal** stores the tuned frequency and audio mode as a chip; clicking a saved chip retunes and restores that mode. Chips persist in `~/.ghosdr/bookmarks.json`.
- **Aircraft** — live Mode S/ADS-B tracker at 1090 MHz, demodulated in Python and decoded with `pyModeS`. Tracks callsign, altitude, speed, track, and CPR-resolved position in a table and map; **Tune 1090 MHz** jumps to the aircraft band.
- **Decode** — NOAA APT and FM RDS live in one tab. NOAA 15/18/19 chips tune a satellite; **Record + decode 30 s** captures audio and renders the grayscale image, with saved NOAA recordings listed for re-decoding. The pass tracker predicts NOAA AOS/LOS and peak elevation from cached TLEs, compensates Doppler when tuning, and can arm a recording for the next good pass. Location is saved in `~/.ghosdr/location.json`; TLEs are cached in `~/.ghosdr/noaa.tle` and refreshed from CelesTrak on demand. FM chips tune broadcast; **Decode live 10 s** or **Decode RDS** on an FM-band IQ recording shows PI, PS, programme type, and RadioText. Weak or noisy captures get a visible error instead of a hang.
- **Ham radio** — 10 m, 6 m, 2 m, and 70 cm presets. Audio modes: FM, AM, USB, LSB, and CW; CW is monitored as a 600 Hz tone. SSB/CW are demodulated in Python, not decoded as digital modes (FT8, RTTY, etc.).
- **Other RF** — in range of a stock RTL-SDR (roughly 24 MHz – 1.7 GHz). Audio is demodulated on the server and played in the browser via WebAudio.
- **HF ham below 24 MHz** — 80/40/20/15 m needs an upconverter or direct-sampling firmware; this RTL2838/R820T dongle has neither.

Sample rate is fixed at 2 MS/s, which gives two IQ samples per 1 Mbit/s Mode S bit.

See [docs/ROADMAP.md](docs/ROADMAP.md) for the beginner-feature plan.
