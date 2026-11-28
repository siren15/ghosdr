"""Canvas spectrum display that stays cheap enough to redraw while tuning."""

from pathlib import Path

from nicegui import dependencies, ui

from ghosdr.waterfall import BANDS

SPECTRUM_WIDTH = 800
SPECTRUM_HEIGHT = 320


class SpectrumView(ui.element):
    """2D-canvas spectrum with an absolute MHz axis and optional band overlay."""

    _js_path = Path(__file__).parent / "spectrum_canvas.js"
    component = dependencies.register_vue_component(
        _js_path, max_time=_js_path.stat().st_mtime
    )

    def __init__(self) -> None:
        super().__init__()
        self._props["width"] = SPECTRUM_WIDTH
        self._props["height"] = SPECTRUM_HEIGHT
        self._props["values"] = []
        self._props["min"] = 0.0
        self._props["max"] = 0.0
        self._props["center"] = 0.0
        self._props["show_bands"] = False
        self._props["bands"] = [
            {"name": name, "low": low, "high": high}
            for name, (low, high) in BANDS.items()
        ]
        self._props["selected_band"] = ""
