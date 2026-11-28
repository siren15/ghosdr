"""Scrolling spectrum waterfall strip rendered by a dedicated niceGUI element."""

from pathlib import Path

from nicegui import dependencies, ui

WATERFALL_WIDTH = 800
# matches the spectrum plot height (h-80) so both read as one instrument panel
WATERFALL_HEIGHT = 320
BANDS = {
    "ADS-B 1080–1100": (1080.0, 1100.0),
    "FM 88–108": (88.0, 108.0),
    "Airband 118–137": (118.0, 137.0),
    "NOAA APT 137–138": (137.0, 138.0),
    "Weather 162–163": (162.0, 163.0),
    "Ham 10 m 28–30": (28.0, 30.0),
    "Ham 6 m 50–54": (50.0, 54.0),
    "2 m 144–148": (144.0, 148.0),
    "70 cm 420–450": (420.0, 450.0),
    "Full RTL 24–1700": (24.0, 1700.0),
}

ADS_B_MHZ = 1090.0


class Waterfall(ui.element):
    """Canvas waterfall strip: one raw dB spectrum row per pixel, newest at top."""

    _js_path = Path(__file__).parent / 'waterfall.js'
    component = dependencies.register_vue_component(
        _js_path, max_time=_js_path.stat().st_mtime
    )

    def __init__(self) -> None:
        super().__init__()
        self._props['width'] = WATERFALL_WIDTH
        self._props['height'] = WATERFALL_HEIGHT
        self._props['rows'] = []
        self._props['min'] = 0.0
        self._props['max'] = 0.0
        self._props['center'] = 0.0
