import asyncio
import base64
import inspect
import json
import os
import queue
import re
import sys
import time
import wave
from collections import deque
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from html import escape
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from fastapi import HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from nicegui import app, ui

from ghosdr.apt import decode_apt, to_png
from ghosdr.audio import AudioStreamer
from ghosdr.bookmarks import BookmarkStore
from ghosdr.browser_audio import BrowserAudio
from ghosdr.device import driver
from ghosdr.device.controller import SDRController
from ghosdr.device.errors import NoDeviceFound, UnableToConnect
from ghosdr.device.stream import SAMPLE_RATE, SampleStream
from ghosdr.finder import Candidate, find_peaks, rank_candidates
from ghosdr.guide import GUIDE_STOPS
from ghosdr.logger import logger
from ghosdr.meter import gain_hint

_LOGGER = logger(__name__)
from ghosdr.plane import AircraftTracker
from ghosdr.rds import decode_iq
from ghosdr.recorder import Recorder
from ghosdr.satellites import (
    LocationStore,
    PassTracker,
    TLEStore,
    format_pass_time,
)
from ghosdr.spectrum import reduce_db, spectrum
from ghosdr.spectrum_view import SPECTRUM_WIDTH, SpectrumView
from ghosdr.theme import ThemeStore
from ghosdr.waterfall import ADS_B_MHZ, BANDS, WATERFALL_WIDTH, Waterfall

BLOCK_SIZE = 65536
APP_CSS = (Path(__file__).parent / "theme.css").read_text()

_stream: SampleStream | None = None
_audio: AudioStreamer | None = None
_tracker: AircraftTracker | None = None
_browser_audio: BrowserAudio | None = None
_listen_toggle = None
# The dashboard is built once per browser client. Keep each client's controls so
# a click in one tab cannot update a different tab's audio/theme element.
_browser_audios: dict[int, object] = {}
_listen_toggles: dict[int, object] = {}
_theme_modes: dict[int, object] = {}
_bookmarks = BookmarkStore()
_audio_mode = "FM"
_volume = 0.05
_volume_color = "var(--primary)"
_listen_requested = False
# Silent captures (record + decode) keep demodulation alive without turning on
# browser playback. Count them so overlapping recordings do not stop each other.
_audio_capture_count = 0
_status = "Connecting to RTL-SDR..."
_connect_task: asyncio.Task | None = None
_device_state = ""
_device_retry_seconds = 2.0
_driver_install_running = False
_shutting_down = False
_INITIAL_BAND = "ADS-B 1080–1100"
_band_name = _INITIAL_BAND
_band_min, _band_max = BANDS[_INITIAL_BAND]
_frequency = ADS_B_MHZ
_tuner = None
_frequency_input = None
# NiceGUI fires on_change synchronously for a programmatic number-input write.
# Suppress exactly that loopback plus very recent stale client echoes. The
# short-lived deque is kept for echoes that were already in flight.
_frequency_echoes: deque[tuple[float, float]] = deque()
_suppress_number_echo = False
_slider_input_at = 0.0
_tune_task: asyncio.Task | None = None
_tune_request: float | None = None
_TUNE_DEBOUNCE = 0.08
_scanning = False
_gain_options: tuple[float, ...] = ()
_recordings = Recorder()
_locations = LocationStore()
_theme = ThemeStore()
_theme_mode = None
_tles = TLEStore()
_pass_tracker = PassTracker(_tles)
_pass_task: asyncio.Task | None = None
_record_task: asyncio.Task | None = None
_record_stop: asyncio.Event | None = None
_apt_record_task: asyncio.Task | None = None
_apt_record_stop: asyncio.Event | None = None
_replay_iq: np.ndarray | None = None
_replay_index = 0
_replay_name: str | None = None
_replay_center = ADS_B_MHZ * 1e6
# One FFT per fresh IQ block is shared by the spectrum canvas, waterfall and
# meter. The cache is keyed by the block object so a stream replacement always
# recomputes.
_spectrum_cache: tuple[object, np.ndarray, np.ndarray, float] | None = None
_aircraft_active = False


_SLIDER_JS_HELPER = (
    "<script>"
    "window.ghosdrPaintSlider = (slider) => {"
    "const input = slider.querySelector('input[type=\"range\"]');"
    "const active = slider.querySelector('.track--active');"
    "if (!input || !active) return;"
    "const min = Number(input.min) || 0;"
    "const max = Number(input.max) || 100;"
    "const pct = ((input.value - min) / (max - min)) * 100;"
    "active.style.width = `calc(${pct}% - (var(--thumb-width) / 2) - var(--gap))`;"
    "};"
    "window.ghosdrLayoutSegmented = (group, index) => {"
    "if (!group) return;"
    "const buttons = Array.from(group.querySelectorAll('[data-value]'));"
    "if (!buttons.length) return;"
    "const active = Math.max(0, Math.min(index, buttons.length - 1));"
    "buttons.forEach((button, i) => {"
    "const selected = i === active;"
    "button.setAttribute('aria-checked', String(selected));"
    "button.tabIndex = selected ? 0 : -1;"
    "});"
    "const pill = group.querySelector('.segmented-pill');"
    "const button = buttons[active];"
    "const padLeft = parseFloat(getComputedStyle(group).paddingLeft) || 0;"
    "pill.style.width = `${button.offsetWidth}px`;"
    "pill.style.transform = `translateX(${button.offsetLeft - padLeft}px)`;"
    "if (!group.dataset.ghosdrObserved) {"
    "group.dataset.ghosdrObserved = '1';"
    "new ResizeObserver(() => {"
    "const current = buttons.findIndex(b => b.getAttribute('aria-checked') === 'true');"
    "window.ghosdrLayoutSegmented(group, Math.max(0, current));"
    "}).observe(group);"
    "}"
    "};"
    "window.ghosdrShowPanel = (value) => {"
    "document.querySelectorAll('[data-ghosdr-panel]').forEach((panel) => {"
    "panel.dataset.ghosdrActive = String(panel.dataset.ghosdrPanel === value);"
    "});"
    "};"
    "</script>"
)


class CustomSlider:
    """Pill-style slider matching the volume control.

    Mimics the subset of the ``ui.slider`` interface used elsewhere in the app
    (``.value`` get/set, ``.props`` dict, ``.update()``) so it can be swapped in
    without touching the surrounding call sites. The native range input is
    layered invisibly on top for interaction; the active track is painted
    client-side on drag and re-synced from Python on programmatic updates.
    """

    _counter = 0

    def __init__(
        self,
        *,
        minimum: float,
        maximum: float,
        step: float,
        value: float,
        on_change=None,
        accent_color: str = "var(--primary)",
        aria_label: str = "Slider",
    ) -> None:
        CustomSlider._counter += 1
        self._id = f"ghosdr-slider-{CustomSlider._counter}"
        self.props: dict[str, float] = {
            "min": minimum,
            "max": maximum,
            "step": step,
        }
        self._value = value
        self._accent = accent_color
        self._aria = aria_label
        self._on_change = on_change
        self._element: ui.html | None = None

    @property
    def value(self) -> float:
        return self._value

    @value.setter
    def value(self, new_value: float) -> None:
        self._value = new_value
        self.update()

    def _percent(self) -> float:
        span = self.props["max"] - self.props["min"]
        if span <= 0:
            return 0.0
        return (self._value - self.props["min"]) / span * 100

    @staticmethod
    def _fmt(value: float) -> str:
        text = f"{value:.10f}".rstrip("0").rstrip(".")
        return text or "0"

    def _html(self) -> str:
        pct = self._percent()
        return (
            f'<div class="volume-slider" id="{self._id}" style="--accent-color: {self._accent}">'
            f'<div class="track track--active" style="width: calc({pct:.0f}% - (var(--thumb-width) / 2) - var(--gap))"></div>'
            "<div class=\"thumb\"></div>"
            '<div class="track track--inactive"></div>'
            f'<input type="range" min="{self._fmt(self.props["min"])}" max="{self._fmt(self.props["max"])}" '
            f'step="{self._fmt(self.props["step"])}" value="{self._fmt(self._value)}" aria-label="{self._aria}" '
            'style="position:absolute;inset:0;width:100%;height:100%;margin:0;opacity:0;cursor:ew-resize;" />'
            "</div>"
        )

    def build(self) -> ui.html:
        self._element = ui.html(self._html()).classes("w-full")
        self._element.on(
            "input",
            handler=self._handle_input,
            js_handler=(
                "(event) => {"
                "const input = event.target;"
                "const slider = input.closest('.volume-slider');"
                "if (slider) {"
                "const active = slider.querySelector('.track--active');"
                "const min = Number(input.min) || 0;"
                "const max = Number(input.max) || 100;"
                "const pct = ((input.value - min) / (max - min)) * 100;"
                "active.style.width = `calc(${pct}% - (var(--thumb-width) / 2) - var(--gap))`;"
                "slider.dataset.ghosdrDragging = '1';"
                "clearTimeout(slider._ghosdrDragTimer);"
                "slider._ghosdrDragTimer = setTimeout(() => {"
                "delete slider.dataset.ghosdrDragging;"
                "}, 400);"
                "}"
                "const number = document.querySelector("
                "'input[type=\"number\"][aria-label=\"Frequency (MHz)\"]');"
                "// Server-side slider edits skip writing the Vue-bound number,\n"
                "// so a direct DOM mirror stays put without echoing an event.\n"
                "if (number && document.activeElement !== number) number.value = input.value;"
                "emit(input.value);"
                "}"
            ),
        )
        return self._element

    async def _handle_input(self, event) -> None:
        args = event.args
        raw = args[0] if isinstance(args, (list, tuple)) else args
        value = float(raw)
        # The slider is deliberately unaware of other controls: the callback
        # owns all synchronization (the volume slider uses this class too).
        self._value = value
        if self._on_change is not None:
            result = self._on_change(value)
            if inspect.isawaitable(result):
                await result

    def update(self) -> None:
        """Push min/max/step/value to the browser.

        Use the element's own client rather than ``ui.run_javascript``: change
        handlers run as background tasks, where NiceGUI's implicit client
        context can point at a slot that has already been deleted.
        """
        if self._element is None:
            return
        try:
            client = self._element.client
        except RuntimeError:  # client was disconnected; nothing to repaint
            return
        client.run_javascript(
            f"(()=>{{const s=document.getElementById('{self._id}');"
            "if(s){const i=s.querySelector('input');"
            f"i.min={self._fmt(self.props['min'])};i.max={self._fmt(self.props['max'])};"
            f"i.step={self._fmt(self.props['step'])};"
            "if(s.dataset.ghosdrDragging !== '1'){"
            f"i.value={self._fmt(self._value)};"
            "}"
            "window.ghosdrPaintSlider(s);}})()"
        )


class CustomNumber:
    """Plain number field whose value can be mirrored without Vue echoes.

    NiceGUI's ``ui.number`` re-renders a directly assigned DOM value, so the
    frequency slider had to dispatch an ``input`` event to keep it in sync. That
    generated a second server-side frequency event, which queued extra SDR
    retunes and broke audio playback. This field is updated through JavaScript
    instead, so only genuine user edits reach ``on_change``.
    """

    _counter = 0

    def __init__(
        self,
        label: str,
        *,
        value: float,
        minimum: float,
        maximum: float,
        step: float,
        precision: int,
        on_change=None,
    ) -> None:
        CustomNumber._counter += 1
        self._id = f"ghosdr-number-{CustomNumber._counter}"
        self._label = label
        self.props: dict[str, float] = {
            "min": minimum,
            "max": maximum,
            "step": step,
        }
        self._value = value
        self._precision = precision
        self._on_change = on_change
        self._element: ui.html | None = None

    @property
    def value(self) -> float:
        return self._value

    @value.setter
    def value(self, new_value: float) -> None:
        self._value = new_value
        self.update()

    @staticmethod
    def _fmt(value: float) -> str:
        text = f"{value:.10f}".rstrip("0").rstrip(".")
        return text or "0"

    def _html(self) -> str:
        return (
            f'<div class="ghosdr-number-field" id="{self._id}">'
            f'<label for="{self._id}-input">{self._label}</label>'
            f'<input id="{self._id}-input" type="number" '
            f'min="{self._fmt(self.props["min"])}" '
            f'max="{self._fmt(self.props["max"])}" '
            f'step="{self._fmt(self.props["step"])}" '
            f'value="{self._fmt(self._value)}" '
            f'aria-label="{self._label}" />'
            "</div>"
        )

    def build(self) -> ui.html:
        self._element = ui.html(self._html()).classes("w-full")
        self._element.on(
            "input",
            handler=self._handle_input,
            js_handler="(event) => emit(event.target.value)",
        )
        return self._element

    async def _handle_input(self, event) -> None:
        args = event.args
        raw = args[0] if isinstance(args, (list, tuple)) else args
        if raw in (None, ""):
            return
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return
        self._value = value
        if self._on_change is not None:
            result = self._on_change(
                SimpleNamespace(value=value, sender=self)
            )
            if inspect.isawaitable(result):
                await result

    def update(self) -> None:
        """Push min/max/step/value without recreating the focused input."""
        if self._element is None:
            return
        try:
            client = self._element.client
        except RuntimeError:  # client was disconnected
            return
        client.run_javascript(
            f"(()=>{{const i=document.getElementById('{self._id}-input');"
            "if(i){"
            f"i.min={self._fmt(self.props['min'])};"
            f"i.max={self._fmt(self.props['max'])};"
            f"i.step={self._fmt(self.props['step'])};"
            f"i.value={self._fmt(self._value)};"
            "}}})()"
        )


class SegmentedTabs:
    """Segmented radio-style control for switching ``ui.tab_panels``."""

    _counter = 0

    def __init__(
        self,
        *,
        options: list[tuple[str, str]],
        value: str,
        on_change=None,
        aria_label: str = "Sections",
    ) -> None:
        SegmentedTabs._counter += 1
        self._id = f"ghosdr-segmented-{SegmentedTabs._counter}"
        self._options = list(options)
        self._value = value
        self._on_change = on_change
        self._aria = aria_label
        self._element: ui.html | None = None

    @property
    def value(self) -> str:
        return self._value

    @value.setter
    def value(self, new_value: str) -> None:
        if new_value == self._value:
            return
        self._value = new_value
        self.update()

    def _html(self) -> str:
        buttons = "".join(
            f'<button type="button" role="radio" '
            f'aria-checked="{str(item_value == self._value).lower()}" '
            f'tabindex="{0 if item_value == self._value else -1}" '
            f'data-value="{escape(item_value, quote=True)}">{escape(label)}</button>'
            for item_value, label in self._options
        )
        return (
            f'<div class="segmented-switch" id="{self._id}" role="radiogroup" '
            f'aria-label="{escape(self._aria, quote=True)}">'
            '<div class="segmented-pill" aria-hidden="true"></div>'
            f"{buttons}</div>"
        )

    def build(self) -> ui.html:
        self._element = ui.html(self._html())
        self._element.on(
            "click",
            handler=self._handle_select,
            js_handler=(
                "(event) => {"
                "const button = event.target.closest('[data-value]');"
                "if (!button) return;"
                "const group = button.closest('.segmented-switch');"
                "if (group) window.ghosdrLayoutSegmented("
                "group, Array.from(group.querySelectorAll('[data-value]')).indexOf(button));"
                "window.ghosdrShowPanel(button.dataset.value);"
                "emit(button.dataset.value);"
                "}"
            ),
        )
        self._element.on(
            "keydown",
            handler=self._handle_select,
            js_handler=(
                "(event) => {"
                "if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return;"
                "const button = event.target.closest('[data-value]');"
                "if (!button) return;"
                "const group = button.closest('.segmented-switch');"
                "const buttons = Array.from(group.querySelectorAll('[data-value]'));"
                "const current = buttons.indexOf(button);"
                "const next = event.key === 'ArrowRight'"
                " ? (current + 1) % buttons.length"
                " : (current - 1 + buttons.length) % buttons.length;"
                "event.preventDefault();"
                "window.ghosdrLayoutSegmented(group, next);"
                "window.ghosdrShowPanel(buttons[next].dataset.value);"
                "emit(buttons[next].dataset.value);"
                "}"
            ),
        )
        return self._element

    async def _handle_select(self, event) -> None:
        args = event.args
        value = args[0] if isinstance(args, (list, tuple)) else args
        if value not in {option_value for option_value, _ in self._options}:
            return
        self._value = value
        if self._on_change is not None:
            result = self._on_change(value)
            if inspect.isawaitable(result):
                await result
        self.update()

    def update(self) -> None:
        """Sync the pill and visible panel from Python without client context."""
        if self._element is None:
            return
        try:
            client = self._element.client
        except RuntimeError:  # client was disconnected
            return
        index = next(
            (i for i, (value, _) in enumerate(self._options) if value == self._value), 0
        )
        client.run_javascript(
            f"window.ghosdrLayoutSegmented(document.getElementById('{self._id}'), {index});"
            f"window.ghosdrShowPanel({json.dumps(self._value)});"
        )


class TactileToggle:
    """Rectangular switch matching the sample tactile-toggle markup.

    The button owns its visual state in the browser; Python keeps the
    authoritative value so programmatic changes can be pushed back down.
    """

    _counter = 0

    def __init__(
        self,
        *,
        label: str,
        value: bool = False,
        on_change=None,
        disabled: bool = False,
    ) -> None:
        TactileToggle._counter += 1
        self._id = f"ghosdr-toggle-{TactileToggle._counter}"
        self._label = label
        self._value = bool(value)
        self._on_change = on_change
        self._disabled = bool(disabled)
        self._element: ui.html | None = None

    @property
    def value(self) -> bool:
        return self._value

    @value.setter
    def value(self, new_value: bool) -> None:
        new_value = bool(new_value)
        if new_value == self._value:
            return
        self._value = new_value
        self.update()

    def _html(self) -> str:
        checked = "true" if self._value else "false"
        disabled = " disabled" if self._disabled else ""
        return (
            f'<div class="toggle-row" id="{self._id}">'
            f'<button type="button" class="tactile-toggle" role="switch" '
            f'aria-checked="{checked}" aria-label="{escape(self._label, quote=True)}"{disabled}>'
            '<span class="tactile-thumb"></span>'
            "</button>"
            f'<span class="toggle-label">{escape(self._label)}</span>'
            "</div>"
        )

    def build(self) -> ui.html:
        self._element = ui.html(self._html())
        self._element.on(
            "click",
            handler=self._handle_click,
            js_handler=(
                "(event) => {"
                "const row = event.target.closest('.toggle-row');"
                "const toggle = row && row.querySelector('.tactile-toggle');"
                "if (!toggle || toggle.disabled) return;"
                "const next = toggle.getAttribute('aria-checked') !== 'true';"
                "toggle.setAttribute('aria-checked', String(next));"
                "emit(next);"
                "}"
            ),
        )
        return self._element

    async def _handle_click(self, event) -> None:
        args = event.args
        checked = args[0] if isinstance(args, (list, tuple)) else args
        # NiceGUI JSON-encodes custom event arguments, so a boolean emitted by
        # the client arrives as the string "true"/"false" on the server.
        if isinstance(checked, str):
            normalized = checked.strip().lower()
            if normalized in {"true", "1"}:
                checked = True
            elif normalized in {"false", "0"}:
                checked = False
        elif (
            isinstance(checked, int)
            and not isinstance(checked, bool)
            and checked in (0, 1)
        ):
            checked = bool(checked)
        if not isinstance(checked, bool):
            self.update()
            return
        if self._disabled or checked == self._value:
            self.update()  # restore the DOM if a stale click slipped through
            return
        self._value = checked
        if self._on_change is not None:
            result = self._on_change(checked)
            if inspect.isawaitable(result):
                await result
        self.update()

    def update(self) -> None:
        """Push the authoritative state to the browser without client context."""
        if self._element is None:
            return
        try:
            client = self._element.client
        except RuntimeError:  # client was disconnected
            return
        checked = "true" if self._value else "false"
        client.run_javascript(
            f"(()=>{{const row=document.getElementById('{self._id}');"
            "if(row){const toggle=row.querySelector('.tactile-toggle');"
            f"if(toggle) toggle.setAttribute('aria-checked','{checked}');}}}})()"
        )


# Plotly resolves colours when it builds the figure, before CSS variables are
# available. Use a mid-tone stone that reads on both light and dark surfaces;
# theme.css overrides the SVG text/grid colours with the live palette values.
_PLOT_SERIES = "#78716C"
_PLOT_SERIES_FILL = "rgba(120,113,108,0.14)"
_PLOT_GRID = "rgba(120,113,108,0.18)"
_PLOT_AXIS = "rgba(120,113,108,0.30)"
_PLOT_TEXT = "#57534E"
_PLOT_TOOLTIP_BG = "#FAF9F7"
_PLOT_TOOLTIP_BORDER = "#A8A29E"
_PLOT_TOOLTIP_TEXT = "#1C1917"

_SPECTRUM_LAYOUT = {
    "title": "Spectrum",
    "paper_bgcolor": "rgba(0,0,0,0)",
    "plot_bgcolor": "rgba(0,0,0,0)",
    "font": {
        "color": _PLOT_TEXT,
        "family": "Inter, ui-sans-serif, system-ui, sans-serif",
        "size": 11,
    },
    "xaxis": {
        "title": "Frequency (MHz)",
        "gridcolor": _PLOT_GRID,
        "linecolor": _PLOT_AXIS,
        "zerolinecolor": _PLOT_AXIS,
    },
    "yaxis": {
        "title": "dB",
        "gridcolor": _PLOT_GRID,
        "linecolor": _PLOT_AXIS,
        "zerolinecolor": _PLOT_AXIS,
    },
    "margin": {"l": 58, "r": 18, "t": 36, "b": 46},
    "hoverlabel": {
        "bgcolor": _PLOT_TOOLTIP_BG,
        "bordercolor": _PLOT_TOOLTIP_BORDER,
        "font": {"color": _PLOT_TOOLTIP_TEXT},
    },
}
_AIRCRAFT_COLUMNS = [
    {"name": "icao", "label": "ICAO", "field": "icao", "align": "left"},
    {"name": "callsign", "label": "Callsign", "field": "callsign", "align": "left"},
    {"name": "altitude", "label": "Altitude", "field": "altitude", "align": "right"},
    {"name": "speed", "label": "Speed", "field": "speed", "align": "right"},
    {"name": "track", "label": "Track", "field": "track", "align": "right"},
    {"name": "position", "label": "Position", "field": "position", "align": "right"},
    {"name": "seen", "label": "Seen", "field": "seen", "align": "right"},
]


def _spectrum_figure(
    mhz,
    db,
    center_mhz: float,
    *,
    show_bands: bool = False,
    selected_band: str | None = None,
) -> dict:
    layout = dict(_SPECTRUM_LAYOUT)
    shapes = [
        {
            "type": "line",
            "x0": center_mhz,
            "x1": center_mhz,
            "yref": "paper",
            "y0": 0,
            "y1": 1,
            "line": {"color": _PLOT_SERIES, "width": 2},
        }
    ]
    annotations: list[dict] = []
    if show_bands and len(mhz):
        view_min, view_max = min(mhz), max(mhz)
        palette = ("#D97706", "#2563EB", "#16A34A", "#A8A29E", "#DC2626")
        for index, (name, (low, high)) in enumerate(BANDS.items()):
            left, right = max(low, view_min), min(high, view_max)
            if left >= right:
                continue
            selected = name == selected_band
            shapes.append(
                {
                    "type": "rect",
                    "xref": "x",
                    "x0": left,
                    "x1": right,
                    "yref": "paper",
                    "y0": 0,
                    "y1": 1,
                    "fillcolor": palette[index % len(palette)],
                    "opacity": 0.18 if selected else 0.07,
                    "layer": "below",
                    "line": {"width": 0},
                }
            )
            annotations.append(
                {
                    "x": (left + right) / 2,
                    "y": 1.0,
                    "yref": "paper",
                    "text": name,
                    "showarrow": False,
                    "font": {"size": 9, "color": _PLOT_TEXT},
                    "xanchor": "center",
                }
            )
        layout["margin"] = {**_SPECTRUM_LAYOUT["margin"], "t": 60}
    layout["shapes"] = shapes
    layout["annotations"] = annotations
    return {
        "data": [{
            "type": "scattergl",
            "mode": "lines",
            "x": mhz,
            "y": db,
            "line": {"color": _PLOT_SERIES, "width": 1.6},
            # A filled scattergl trace rebuilds its WebGL geometry on every
            # restyle and stalls the browser during tuning; a bare line stays
            # live without interrupting audio playback.
        }],
        "layout": layout,
    }


def _band_for(mhz: float) -> str | None:
    return next(
        (name for name, (low, high) in BANDS.items() if low <= mhz <= high), None
    )


def _recording_frequency(name: str) -> float | None:
    match = re.search(r"_(\d+\.\d+)_(?:audio|iq)_", name)
    return float(match.group(1)) if match else None


def _is_apt_recording(item) -> bool:
    frequency = _recording_frequency(item.name)
    return item.kind == "audio" and frequency is not None and 136.5 <= frequency <= 138.5


def _is_rds_recording(item) -> bool:
    frequency = _recording_frequency(item.name)
    return item.kind == "iq" and frequency is not None and 88.0 <= frequency <= 108.0


def _current_iq() -> tuple[np.ndarray | None, float]:
    if _replay_iq is not None:
        block = _replay_iq[_replay_index : _replay_index + BLOCK_SIZE]
        return (block if block.size else None), _replay_center
    if _stream is None:
        return None, ADS_B_MHZ * 1e6
    return _stream.latest, _stream.center_freq


def _cached_spectrum() -> tuple[np.ndarray, np.ndarray, float] | None:
    """Return the plot-resolution spectrum for the current IQ block."""
    global _spectrum_cache
    block, center_hz = _current_iq()
    if block is None:
        return None
    cached = _spectrum_cache
    if cached is not None and cached[0] is block and cached[3] == center_hz:
        return cached[1], cached[2], center_hz
    mhz, db = spectrum(block, center_hz, SAMPLE_RATE, max_points=2000)
    _spectrum_cache = (block, mhz, db, center_hz)
    return mhz, db, center_hz


def _aircraft_rows(records: list[dict]) -> list[dict]:
    now = time.time()
    rows = []
    for record in sorted(records, key=lambda item: item["callsign"] or item["icao"]):
        altitude, speed, track = (
            record["altitude"],
            record["speed"],
            record["track"],
        )
        latitude, longitude = record["latitude"], record["longitude"]
        rows.append({
            "icao": record["icao"],
            "callsign": record["callsign"] or "—",
            "altitude": f"{altitude:,} ft" if altitude is not None else "—",
            "speed": f"{round(speed)} kt" if speed is not None else "—",
            "track": f"{round(track)}°" if track is not None else "—",
            "position": (
                f"{latitude:.3f}, {longitude:.3f}"
                if latitude is not None and longitude is not None
                else "—"
            ),
            "seen": f"{max(0, round(now - record['last_seen']))}s",
        })
    return rows


def _aircraft_map_figure(records: list[dict]) -> dict:
    positioned = [
        record
        for record in records
        if record["latitude"] is not None and record["longitude"] is not None
    ]
    latitudes = [float(record["latitude"]) for record in positioned]
    longitudes = [float(record["longitude"]) for record in positioned]
    labels = [record["callsign"] or record["icao"] for record in positioned]
    center = (
        {"lat": sum(latitudes) / len(latitudes), "lon": sum(longitudes) / len(longitudes)}
        if positioned
        else {"lat": 0, "lon": 0}
    )
    return {
        "data": [{
            "type": "scattermap",
            "mode": "markers+text",
            "lat": latitudes,
            "lon": longitudes,
            "text": labels,
            "textposition": "top center",
            "marker": {"size": 11, "color": _PLOT_SERIES},
            "hovertemplate": "%{text}<extra></extra>",
        }],
        "layout": {
            "map": {"style": "open-street-map", "center": center, "zoom": 4 if positioned else 1},
            "margin": {"l": 0, "r": 0, "t": 0, "b": 0},
            "paper_bgcolor": "rgba(0,0,0,0)",
            "uirevision": "aircraft",
        },
    }


@app.get('/audio.pcm')
async def audio_pcm() -> StreamingResponse:
    """Stream 48 kHz mono float32 PCM to the browser's WebAudio player."""

    async def chunks() -> AsyncIterator[bytes]:
        while _audio is None:
            await asyncio.sleep(0.5)
        audio = _audio
        subscriber = audio.subscribe()
        try:
            while True:
                try:
                    chunk = await asyncio.to_thread(subscriber.get, True, 0.5)
                except queue.Empty:
                    continue
                if chunk is None:
                    break
                yield chunk
        finally:
            audio.unsubscribe(subscriber)

    return StreamingResponse(
        chunks(),
        media_type='application/octet-stream',
        headers={'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'},
    )


@app.get('/recordings/{name}')
async def recording_file(name: str) -> FileResponse:
    path = _recordings.path(name)
    if path is None:
        raise HTTPException(status_code=404, detail="Recording not found")
    media = "audio/wav" if path.suffix == ".wav" else "application/octet-stream"
    return FileResponse(path, media_type=media, filename=name)


def remove_recording_file(name: str) -> bool:
    """Delete a recording and stop replaying it if it is currently loaded."""
    global _replay_iq, _replay_index, _replay_name
    if not _recordings.delete(name):
        return False
    if _replay_name == name:
        _replay_iq = None
        _replay_index = 0
        _replay_name = None
    return True


@app.delete('/recordings/{name}')
async def delete_recording_file(name: str) -> dict[str, str]:
    if not remove_recording_file(name):
        raise HTTPException(status_code=404, detail="Recording not found")
    return {"deleted": name}


@app.post('/theme')
async def set_theme_preference(dark: bool) -> dict[str, bool]:
    """Persist an explicit theme choice made in the browser."""
    _theme.set(dark)
    for mode in _theme_mode_views():
        mode.value = dark
    return {"dark": dark}


def _set_device_status(state: str, message: str, *, warn: bool = False) -> None:
    """Update the status pill and log only when the device state changes."""
    global _status, _device_state
    _status = message
    if state == _device_state:
        return
    _device_state = state
    if warn:
        _LOGGER.warning("%s", message)
    else:
        _LOGGER.info("%s", message)


def _browser_audio_views() -> list:
    """Registered browser audio elements, including a test stub if present."""
    views = list(_browser_audios.values())
    if _browser_audio is not None and not any(
        view is _browser_audio for view in views
    ):
        views.append(_browser_audio)
    return views


def _listen_toggle_views() -> list:
    """Registered Listen toggles, including a test stub if present."""
    views = list(_listen_toggles.values())
    if _listen_toggle is not None and not any(view is _listen_toggle for view in views):
        views.append(_listen_toggle)
    return views


def _theme_mode_views() -> list:
    """Registered dark-mode elements, including a test stub if present."""
    views = list(_theme_modes.values())
    if _theme_mode is not None and not any(view is _theme_mode for view in views):
        views.append(_theme_mode)
    return views


def _unregister_client_views(client_id: int) -> None:
    """Forget controls owned by a browser client that has been deleted."""
    _browser_audios.pop(client_id, None)
    _listen_toggles.pop(client_id, None)
    _theme_modes.pop(client_id, None)


def _run_browser_audio_action(action: str) -> None:
    """Call a browser-audio method once its Vue component has mounted."""
    script = (
        "(() => {let n = 0; const run = () => {"
        "const audio = window.ghosdrBrowserAudio;"
        f"if (audio && typeof audio.{action} === 'function') audio.{action}();"
        "else if (n++ < 30) setTimeout(run, 100);"
        "}; run();})()"
    )
    for view in _browser_audio_views():
        try:
            view.client.run_javascript(script)
        except (AttributeError, RuntimeError):  # stub or client was disconnected
            continue


def _pause_browser_audio_for_reconnect() -> None:
    """Stop playback now so enabling it again restarts the browser stream."""
    views = _browser_audio_views()
    if not views:
        return
    for view in views:
        view.props["enabled"] = False
        view.update()
    _run_browser_audio_action("disablePlayback")


def _on_stream_error(stream: SampleStream, error: Exception, lost: asyncio.Event) -> None:
    """Handle an unplug reported by the stream's reader thread."""
    if _stream is not stream:
        return
    _set_device_status(
        "lost", "RTL-SDR disconnected — waiting to reconnect", warn=True
    )
    _LOGGER.debug("RTL-SDR read failed: %s", error)
    _pause_browser_audio_for_reconnect()
    lost.set()


def _connection_error_is_missing_driver(error: Exception) -> bool:
    """Check the wrapped ``UnableToConnect`` cause as well as the error itself."""
    cause = getattr(error, "cause", None)
    if isinstance(cause, Exception) and driver.is_missing_driver(cause):
        return True
    return driver.is_missing_driver(error)


async def _connect_once(lost: asyncio.Event) -> None:
    global _stream, _audio, _tracker
    _status = "Connecting to RTL-SDR…"
    try:
        sdr = await asyncio.to_thread(SDRController().connect_to_device)
        stream = SampleStream(sdr, block_size=BLOCK_SIZE)
    except (NoDeviceFound, UnableToConnect, OSError) as error:
        _LOGGER.debug("RTL-SDR not available: %s", error)
        if _connection_error_is_missing_driver(error):
            _set_device_status(
                "driver-missing",
                "RTL-SDR found — its WinUSB driver is not installed",
                warn=True,
            )
        else:
            _set_device_status(
                "waiting", "Waiting for RTL-SDR — plug it in to connect"
            )
        return
    except Exception as error:
        _LOGGER.warning("Unexpected RTL-SDR connect error: %s", error, exc_info=True)
        _set_device_status("waiting", "Waiting for RTL-SDR — plug it in to connect")
        return

    loop = asyncio.get_running_loop()

    def report_error(error: Exception, stream: SampleStream = stream) -> None:
        def notify() -> None:
            _on_stream_error(stream, error, lost)

        try:
            loop.call_soon_threadsafe(notify)
        except RuntimeError:  # loop closed during shutdown
            pass

    stream.on_error = report_error
    await stream.start()
    _stream = stream
    _tracker = AircraftTracker(stream)
    _tracker.enabled = _aircraft_active
    _tracker.start()
    _audio = AudioStreamer(stream, mode=_audio_mode, volume=_volume)
    if abs(stream.center_freq - _frequency * 1e6) > 1:
        # Defer to the tune worker so connecting stays a single await and a
        # failed retune cannot prevent the UI from reporting the device.
        schedule_tune(_frequency)
    _set_device_status("connected", "RTL-SDR connected")
    if _listen_requested:
        # Force a false → true transition so the browser restarts its PCM
        # fetch after a disconnect, even if a late UI event re-enabled it.
        _pause_browser_audio_for_reconnect()
        set_listen(True)


async def install_usb_driver() -> None:
    """Run the bundled Windows driver installer, then let the supervisor retry."""
    global _driver_install_running
    if _driver_install_running:
        return
    _driver_install_running = True
    try:
        try:
            result = await asyncio.to_thread(driver.install_driver)
        except FileNotFoundError as error:
            ui.notify(str(error), type="negative", timeout=15000)
            return
        except Exception as error:  # noqa: BLE001 - reported to the user
            ui.notify(
                f"Could not start the driver installer: {error}",
                type="negative",
            )
            return
        if result == "silent":
            ui.notify("Installing the RTL-SDR USB driver…", type="info")
        else:
            ui.notify(
                "In Zadig, select 'Bulk-In, Interface (Interface 0)', keep "
                "WinUSB, then click Install Driver.",
                type="info",
                timeout=15000,
            )
    finally:
        _driver_install_running = False


async def _release_stream() -> None:
    """Tear down the current device without letting unplug errors escape."""
    global _stream, _audio, _tracker, _audio_capture_count
    if _audio is not None:
        _audio.stop()
        _audio = None
    # Subscribers from the old device are gone; do not let their cleanup stop
    # an AudioStreamer created after a reconnect.
    _audio_capture_count = 0
    if _tracker is not None:
        _tracker.stop()
        _tracker.clear()
        _tracker = None
    stream = _stream
    _stream = None
    if stream is not None:
        await stream.stop()


async def _device_supervisor() -> None:
    """Keep trying until a device appears, then watch it for unplugs."""
    lost = asyncio.Event()
    while not _shutting_down:
        try:
            if _stream is None:
                lost = asyncio.Event()
                await _connect_once(lost)
            if _stream is None:
                await asyncio.sleep(_device_retry_seconds)
                continue
            await lost.wait()
            if _shutting_down:
                return
            await _release_stream()
            await asyncio.sleep(_device_retry_seconds)
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("RTL-SDR supervisor error; retrying")
            await _release_stream()
            await asyncio.sleep(_device_retry_seconds)


async def ensure_stream() -> None:
    global _connect_task
    if _shutting_down:
        return
    if _connect_task is None or _connect_task.done():
        _connect_task = asyncio.create_task(_device_supervisor())


async def shutdown() -> None:
    global _browser_audio, _listen_requested, _audio_capture_count, _connect_task
    global _tune_task, _tune_request, _scanning, _record_task, _record_stop
    global _apt_record_task, _apt_record_stop, _replay_iq, _replay_index, _replay_name
    global _pass_task, _shutting_down, _device_state
    _shutting_down = True
    _listen_requested = False
    _audio_capture_count = 0
    _browser_audio = None
    _browser_audios.clear()
    _listen_toggles.clear()
    _theme_modes.clear()
    _replay_iq = None
    _replay_index = 0
    _replay_name = None
    if _pass_task is not None:
        _pass_task.cancel()
        try:
            await _pass_task
        except asyncio.CancelledError:
            pass
        except Exception:
            _LOGGER.warning("Pass task failed during shutdown", exc_info=True)
        _pass_task = None
    if _record_stop is not None:
        _record_stop.set()
    if _record_task is not None:
        try:
            await asyncio.wait_for(_record_task, 2.0)
        except (TimeoutError, asyncio.CancelledError):
            _record_task.cancel()
        _record_task = None
        _record_stop = None
    if _apt_record_stop is not None:
        _apt_record_stop.set()
    if _apt_record_task is not None:
        try:
            await asyncio.wait_for(_apt_record_task, 2.0)
        except (TimeoutError, asyncio.CancelledError):
            _apt_record_task.cancel()
        _apt_record_task = None
        _apt_record_stop = None
    if _connect_task is not None:
        _connect_task.cancel()
        try:
            await _connect_task
        except asyncio.CancelledError:
            pass
        except Exception as error:  # noqa: BLE001 - shutdown must not fail here
            _LOGGER.debug("Device supervisor stopped during shutdown: %s", error)
        _connect_task = None
    await _release_stream()
    _tune_request = None
    _scanning = False
    if _tune_task is not None:
        _tune_task.cancel()
        _tune_task = None
    _device_state = ""


async def tune(mhz: float) -> None:
    """Tune the SDR only; UI synchronization happens in ``set_frequency``."""
    if _stream is not None:
        await _stream.tune(round(mhz * 1e6))


async def _tune_worker() -> None:
    global _status, _tune_request
    while True:
        await asyncio.sleep(_TUNE_DEBOUNCE)
        if _stream is None or _scanning or _tune_request is None:
            continue
        frequency = _tune_request
        _tune_request = None
        if getattr(_stream, "failed", False) or getattr(_stream, "closed", False):
            # Keep the request so it can be applied after reconnect.
            _tune_request = frequency
            await asyncio.sleep(0.05)
            continue
        try:
            await tune(frequency)
            if _audio is not None:
                _audio.on_retune()
        except Exception as error:  # noqa: BLE001 - keep tuning worker alive
            _status = f"Tune failed: {error}"
            if _tune_request is None:
                _tune_request = frequency


def schedule_tune(mhz: float) -> None:
    global _tune_request, _tune_task
    _tune_request = mhz
    if _tune_task is None or _tune_task.done():
        _tune_task = asyncio.create_task(_tune_worker())


def set_listen(enabled: bool) -> None:
    """Start/stop demodulation and the browser's audio stream."""
    global _listen_requested, _status
    _listen_requested = enabled
    for toggle in _listen_toggle_views():
        toggle.value = enabled
    views = _browser_audio_views()
    for view in views:
        view.props['enabled'] = enabled
        view.update()
    if views:
        _run_browser_audio_action(
            "enablePlayback" if enabled else "disablePlayback"
        )
    if not enabled:
        if _audio is not None and _audio_capture_count == 0:
            _audio.stop()
        return
    if _audio is None:
        _status = "Audio will start when RTL-SDR connects"
        return
    _audio.start()


def start_audio_capture() -> None:
    """Start demodulation for recording without enabling browser playback."""
    global _audio_capture_count
    if _audio is None:
        return
    _audio_capture_count += 1
    _audio.start()


def stop_audio_capture() -> None:
    """Release a capture and stop silent demodulation once nothing needs it."""
    global _audio_capture_count
    _audio_capture_count = max(0, _audio_capture_count - 1)
    if _audio_capture_count == 0 and not _listen_requested and _audio is not None:
        _audio.stop()


async def build_ui() -> None:
    global _tuner, _frequency_input, _browser_audio, _listen_toggle
    global _band_name, _band_min, _band_max, _frequency, _theme_mode
    client = ui.context.client
    # A reload (or a second browser tab) must not inherit another session's
    # band limits while the controls are built with the default frequency.
    _band_name = _INITIAL_BAND
    _band_min, _band_max = BANDS[_INITIAL_BAND]
    _frequency = ADS_B_MHZ
    _listen_toggle = None
    theme_css = json.dumps(APP_CSS)
    saved_theme = _theme.get()
    theme_literal = (
        json.dumps("dark" if saved_theme else "light")
        if saved_theme is not None
        else "null"
    )
    ui.add_head_html(
        '<meta name="color-scheme" content="light dark" />'
        f'<script>(()=>{{const theme={theme_literal};'
        "if(theme) document.documentElement.dataset.ghosdrTheme=theme;"
        "window.ghosdrToggleTheme=()=>{"
        "const root=document.documentElement;"
        "const active=root.dataset.ghosdrTheme;"
        "const dark=active ? active==='dark' : "
        "matchMedia('(prefers-color-scheme: dark)').matches;"
        "const next=!dark;"
        "root.dataset.ghosdrTheme=next?'dark':'light';"
        "fetch('/theme?dark='+encodeURIComponent(next),{method:'POST'})"
        ".catch(()=>{});"
        "};"
        "})();</script>"
        '<script>document.head.insertBefore(Object.assign('
        'document.createElement("style"), {textContent: ' + theme_css + '}), '
        'document.head.firstChild);</script>'
        + _SLIDER_JS_HELPER
    )

    theme_button = None

    def toggle_theme() -> None:
        """Let the browser flip the theme without waiting for a JS result."""
        if theme_button is None:
            return
        try:
            theme_button.client.run_javascript(
                "window.ghosdrToggleTheme && window.ghosdrToggleTheme();"
            )
        except RuntimeError:  # client disconnected while the theme changed
            pass

    theme_mode = ui.dark_mode(value=saved_theme)
    _theme_mode = theme_mode
    _theme_modes[client.id] = theme_mode

    def set_band_selection(name: str) -> None:
        """Update the band select without echoing a fresh band tune.

        ``on_band_change`` would otherwise run when the value is assigned
        programmatically and tune to the band midpoint before the caller sets
        the real frequency. Mark the band as current first so that echo is
        ignored, then let the caller apply limits and frequency together.
        """
        global _band_name
        if band_select.value == name:
            return
        _band_name = name
        band_select.value = name

    async def tune_adsb() -> None:
        if _tracker is not None:
            _tracker.clear()
        set_band_selection(_INITIAL_BAND)
        await apply_band(_INITIAL_BAND, frequency=ADS_B_MHZ)
        waterfall.props['rows'] = []

    def set_audio_mode(mode: str) -> None:
        global _audio_mode
        _audio_mode = mode.upper()
        if _audio is not None:
            _audio.set_mode(_audio_mode)

    def set_volume(percent: float | None) -> None:
        global _volume
        percent = float(percent or 0)
        _volume = max(0.0, min(1.0, percent / 100))
        volume_label.set_text(f"Volume {round(percent)}%")
        if _audio is not None:
            _audio.set_volume(_volume)

    async def apply_gain(value) -> None:
        global _status
        # NiceGUI selects pass a ValueChangeEventArguments; custom controls
        # and direct calls pass the value itself. Accept both shapes.
        value = getattr(value, "value", value)
        if value is None:
            return
        gain: float | str = "auto" if value == "Auto" else float(value)
        if _stream is None:
            _status = "RTL-SDR unavailable"
            return
        try:
            await _stream.set_gain(gain)
        except Exception as error:  # noqa: BLE001 - device APIs vary
            _status = f"Gain change failed: {error}"

    def refresh_gain_options() -> None:
        global _gain_options
        if _stream is None:
            return
        values = _stream.gain_values
        if values == _gain_options:
            return
        _gain_options = values
        options = ["Auto", *(str(value) for value in values)]
        gain = _stream.gain
        current = "Auto" if isinstance(gain, str) else str(float(gain))
        gain_select.options = options
        gain_select.value = current if current in options else "Auto"
        gain_select.update()

    async def update_meter() -> None:
        refresh_gain_options()
        block, _ = _current_iq()
        if block is None:
            meter_label.set_text("Signal -- dBFS · SNR -- dB")
            meter_progress.value = 0
            gain_hint_label.set_text("Waiting for RTL-SDR")
        else:
            # dBFS only needs a cheap RMS; reuse the spectrum the waterfall
            # already computed for SNR instead of running another FFT.
            dbfs = 10.0 * np.log10(float(np.mean(np.abs(block) ** 2)) + 1e-12)
            cached = _cached_spectrum()
            snr = (
                max(0.0, float(np.max(cached[1]) - np.median(cached[1])))
                if cached is not None
                else 0.0
            )
            meter_label.set_text(f"Signal {dbfs:.1f} dBFS · SNR {snr:.1f} dB")
            meter_progress.value = min(1.0, max(0.0, (dbfs + 100) / 90))
            meter_progress.props["color"] = "negative" if dbfs > -6 else "primary"
            gain_hint_label.set_text(gain_hint(dbfs))
        meter_progress.update()

    async def decode_recording(item) -> None:
        path = _recordings.path(item.name)
        if path is None:
            return
        apt_status.set_text(f"Decoding {item.name}…")

        def work() -> tuple[np.ndarray, bytes]:
            with wave.open(str(path), "rb") as handle:
                frames = handle.readframes(handle.getnframes())
                rate = handle.getframerate()
            samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768
            image = decode_apt(samples, rate)
            return image, to_png(image)

        try:
            image, png = await asyncio.to_thread(work)
            source = "data:image/png;base64," + base64.b64encode(png).decode()
            apt_image.source = source
            apt_image.update()
            apt_status.set_text(f"Decoded {image.shape[0]} lines from {item.name}")
        except Exception as error:  # noqa: BLE001 - decode errors belong in the UI
            apt_status.set_text(f"APT decode failed: {error}")

    async def run_apt_record(
        stop: asyncio.Event, duration_s: int = 30
    ) -> None:
        global _apt_record_task, _apt_record_stop
        apt_record_button.text = "Stop"
        capturing = False
        try:
            if _audio is None:
                apt_status.set_text("RTL-SDR audio unavailable")
                return
            start_audio_capture()
            capturing = True
            audio_mode_select.value = "FM"
            set_audio_mode("FM")
            frequency = _frequency
            subscriber = _audio.subscribe()
            pcm = bytearray()
            deadline = time.monotonic() + duration_s
            try:
                while time.monotonic() < deadline and not stop.is_set():
                    try:
                        chunk = await asyncio.to_thread(subscriber.get, True, 0.2)
                    except queue.Empty:
                        continue
                    if chunk is None:
                        break
                    pcm.extend(chunk)
                    elapsed = min(duration_s, time.monotonic() - (deadline - duration_s))
                    apt_status.set_text(
                        f"Recording audio {elapsed:.0f}/{duration_s} s"
                    )
            finally:
                _audio.unsubscribe(subscriber)
            if not pcm:
                apt_status.set_text("No audio captured")
                return
            recording = _recordings.save_audio(
                bytes(pcm), frequency, "FM", duration_s
            )
            apt_status.set_text(f"Saved {recording.name}; decoding…")
            render_apt_recordings()
            await decode_recording(recording)
        finally:
            if capturing:
                stop_audio_capture()
            _apt_record_task = None
            _apt_record_stop = None
            apt_record_button.text = "Record + decode 30 s"

    async def toggle_apt_record() -> None:
        global _apt_record_task, _apt_record_stop
        if _apt_record_task is not None and not _apt_record_task.done():
            if _apt_record_stop is not None:
                _apt_record_stop.set()
            apt_status.set_text("Stopping…")
            return
        _apt_record_stop = asyncio.Event()
        _apt_record_task = asyncio.create_task(run_apt_record(_apt_record_stop))

    def remove_recording(item, status) -> None:
        was_replaying = _replay_name == item.name
        if not remove_recording_file(item.name):
            status.set_text(f"Could not remove {item.name}")
            return
        status.set_text(f"Removed {item.name}")
        if was_replaying:
            replay_status.set_text(f"Removed replay file {item.name}")
        render_recordings()
        render_apt_recordings()

    def render_apt_recordings() -> None:
        apt_column.clear()
        with apt_column:
            items = [item for item in _recordings.items() if _is_apt_recording(item)]
            if not items:
                ui.label("No NOAA recordings yet").classes("text-sm text-grey")
            for item in items:
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    ui.label(
                        f"{item.duration_s}s · {item.size_bytes / 1_000_000:.1f} MB · {item.name}"
                    ).classes("text-sm")
                    ui.button("Decode", on_click=lambda _, i=item: decode_recording(i))
                    ui.button(
                        "Remove",
                        icon="delete",
                        on_click=lambda _, i=item: remove_recording(i, apt_status),
                    ).props("outline color=negative")

    def render_passes(passes) -> None:
        pass_column.clear()
        with pass_column:
            if not passes:
                ui.label("No NOAA passes above 10° in the next 48 h").classes(
                    "text-sm text-grey"
                )
                return
            for item in passes:
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    ui.label(
                        f"{item.name} · {format_pass_time(item.aos)} · "
                        f"{item.max_elevation:.0f}° · {item.duration_s / 60:.0f} min · "
                        f"Doppler {item.doppler_khz:+.1f} kHz"
                    ).classes("text-sm")
                    ui.button(
                        "Tune", on_click=lambda _, p=item: tune_pass(p)
                    )
                    ui.button(
                        "Record",
                        icon="radio",
                        on_click=lambda _, p=item: toggle_pass_record(p),
                    )

    async def predicted_passes() -> tuple:
        location = _locations.get()
        if location is None:
            return ()
        return await asyncio.to_thread(
            _pass_tracker.passes,
            location,
            hours=48,
            min_elevation=10.0,
            limit=12,
        )

    async def refresh_passes() -> None:
        if _locations.get() is None:
            pass_column.clear()
            pass_status.set_text("Set your latitude and longitude to see NOAA passes.")
            return
        passes = await predicted_passes()
        age = _tles.age_days()
        suffix = f" · TLEs {age:.1f} d old" if age is not None else ""
        pass_status.set_text(
            f"Next {len(passes)} passes above 10°{suffix}"
            if passes
            else f"No passes above 10° in 48 h{suffix}"
        )
        render_passes(passes)

    async def save_location() -> None:
        try:
            location = _locations.set(float(lat_input.value), float(lon_input.value))
        except (TypeError, ValueError) as error:
            pass_status.set_text(f"Invalid location: {error}")
            return
        lat_input.value = location.latitude
        lon_input.value = location.longitude
        pass_status.set_text(
            f"Location saved: {location.latitude:.2f}, {location.longitude:.2f}"
        )
        await refresh_passes()

    async def use_browser_location() -> None:
        result = await ui.run_javascript(
            """
            new Promise((resolve) => {
              if (!navigator.geolocation) {
                resolve('error:Geolocation unavailable');
                return;
              }
              navigator.geolocation.getCurrentPosition(
                (position) => resolve(`${position.coords.latitude},${position.coords.longitude}`),
                (error) => resolve(`error:${error.message}`),
                { timeout: 10000 }
              );
            });
            """
        )
        text = str(result)
        if text.startswith("error:"):
            pass_status.set_text(f"Browser location failed: {text[6:]}")
            return
        try:
            latitude, longitude = (float(part) for part in text.split(","))
        except ValueError:
            pass_status.set_text("Browser location was not understood")
            return
        lat_input.value = latitude
        lon_input.value = longitude
        await save_location()

    async def refresh_tles() -> None:
        pass_status.set_text("Refreshing NOAA TLEs…")
        try:
            count = await asyncio.to_thread(_tles.refresh)
        except Exception as error:  # noqa: BLE001 - network errors belong in the UI
            pass_status.set_text(f"TLE refresh failed: {error}")
            return
        pass_status.set_text(f"Loaded current TLEs for {count} satellites")
        await refresh_passes()

    async def tune_pass(item) -> None:
        await tune_noaa(item.frequency_mhz + item.doppler_hz / 1_000_000)
        pass_status.set_text(
            f"Tuned {item.name} at {format_pass_time(item.aos)} "
            f"(Doppler {item.doppler_khz:+.1f} kHz)"
        )

    async def record_pass(item) -> None:
        global _apt_record_task, _apt_record_stop
        now = datetime.now(UTC)
        start = item.aos + timedelta(seconds=5)
        end = item.los - timedelta(seconds=5)
        remaining = int((end - now).total_seconds())
        if remaining < 30:
            pass_status.set_text(f"{item.name} pass is over or too short now")
            return
        delay = max(0.0, (start - now).total_seconds())
        duration = min(remaining, 180)
        pass_status.set_text(
            f"Armed for {item.name} at {format_pass_time(item.aos)} · "
            f"recording {duration}s"
        )
        if delay:
            await asyncio.sleep(delay)
        if _apt_record_task is not None and not _apt_record_task.done():
            pass_status.set_text("A NOAA recording is already running")
            return
        await tune_noaa(item.frequency_mhz + item.doppler_hz / 1_000_000)
        stop = asyncio.Event()
        _apt_record_stop = stop
        _apt_record_task = asyncio.create_task(
            run_apt_record(stop, duration_s=duration)
        )
        try:
            await _apt_record_task
        except asyncio.CancelledError:
            stop.set()
            raise
        pass_status.set_text(f"Finished {item.name} pass recording")

    async def toggle_pass_record(item) -> None:
        global _pass_task
        if _pass_task is not None and not _pass_task.done():
            _pass_task.cancel()
            pass_status.set_text(f"Cancelled armed recording for {item.name}")
            return
        if _apt_record_task is not None and not _apt_record_task.done():
            pass_status.set_text("A NOAA recording is already running")
            return
        _pass_task = asyncio.create_task(record_pass(item))
        pass_status.set_text(
            f"Armed for {item.name} at {format_pass_time(item.aos)}"
        )

    async def record_best_pass() -> None:
        passes = await predicted_passes()
        now = datetime.now(UTC)
        candidates = [
            item
            for item in passes
            if now <= item.aos <= now + timedelta(hours=24)
        ]
        if not candidates:
            pass_status.set_text("No NOAA pass in the next 24 h")
            return
        best = max(candidates, key=lambda item: item.max_elevation)
        await toggle_pass_record(best)

    def show_rds(state: dict, source: str) -> None:
        pi = state["pi"] or "—"
        ps = state["ps"] or "—"
        pty = state["pty"] or "—"
        rt = state["rt"] or "—"
        rds_pi.set_text(f"PI {pi}")
        rds_ps.set_text(f"Station {ps}")
        rds_pty.set_text(f"Type {pty}")
        rds_rt.set_text(f"Radio text {rt}")
        rds_status.set_text(
            f"Decoded {source}" if state["pi"] else f"No RDS found in {source}"
        )

    async def decode_rds_recording(item) -> None:
        path = _recordings.path(item.name)
        if path is None:
            return
        rds_status.set_text(f"Loading {item.name}…")

        def work() -> dict:
            return decode_iq(np.load(path), SAMPLE_RATE)

        try:
            state = await asyncio.to_thread(work)
            show_rds(state, item.name)
        except Exception as error:  # noqa: BLE001 - decode errors belong in the UI
            rds_status.set_text(f"RDS decode failed: {error}")

    async def decode_rds_live() -> None:
        if _stream is None:
            rds_status.set_text("RTL-SDR unavailable")
            return
        rds_status.set_text("Capturing 10 s of IQ…")
        inbox: queue.Queue[np.ndarray] = queue.Queue(maxsize=32)

        def listener(block: np.ndarray) -> None:
            try:
                inbox.put_nowait(block.copy())
            except queue.Full:
                inbox.get_nowait()
                inbox.put_nowait(block.copy())

        _stream.add_listener(listener)
        blocks: list[np.ndarray] = []
        deadline = time.monotonic() + 10
        try:
            while time.monotonic() < deadline:
                try:
                    blocks.append(await asyncio.to_thread(inbox.get, True, 0.2))
                except queue.Empty:
                    continue
        finally:
            _stream.remove_listener(listener)
        if not blocks:
            rds_status.set_text("No IQ captured")
            return
        try:
            state = await asyncio.to_thread(decode_iq, np.concatenate(blocks), SAMPLE_RATE)
            show_rds(state, "live capture")
        except Exception as error:  # noqa: BLE001 - decode errors belong in the UI
            rds_status.set_text(f"RDS decode failed: {error}")

    def render_recordings() -> None:
        recordings_column.clear()
        with recordings_column:
            items = _recordings.items()
            if not items:
                ui.label("No recordings yet").classes("text-sm text-grey")
            for item in items:
                url = f"/recordings/{item.name}"
                size_mb = item.size_bytes / 1_000_000
                ui.label(
                    f"{item.name} · {item.duration_s}s · {size_mb:.1f} MB"
                ).classes("text-sm")
                if item.kind == "audio":
                    ui.audio(url).classes("w-full")
                else:
                    ui.button("Replay IQ", on_click=lambda _, i=item: start_replay(i))
                    if _is_rds_recording(item):
                        ui.button(
                            "Decode RDS", on_click=lambda _, i=item: decode_rds_recording(i)
                        )
                    ui.link("Download IQ", url)
                ui.button(
                    "Remove",
                    icon="delete",
                    on_click=lambda _, i=item: remove_recording(i, recording_status),
                ).props("outline color=negative")

    async def run_record(kind: str, stop: asyncio.Event) -> None:
        global _record_task, _record_stop
        capturing = False
        try:
            duration = 30 if kind == "Audio 30s" else 10
            frequency = _frequency
            if kind == "Audio 30s":
                if _audio is None:
                    recording_status.set_text("RTL-SDR unavailable")
                    return
                start_audio_capture()
                capturing = True
                subscriber = _audio.subscribe()
                pcm = bytearray()
                deadline = time.monotonic() + duration
                try:
                    while time.monotonic() < deadline and not stop.is_set():
                        try:
                            chunk = await asyncio.to_thread(
                                subscriber.get, True, 0.2
                            )
                        except queue.Empty:
                            continue
                        if chunk is None:
                            break
                        pcm.extend(chunk)
                        elapsed = min(duration, time.monotonic() - (deadline - duration))
                        recording_status.set_text(
                            f"Recording audio {elapsed:.0f}/{duration}s"
                        )
                finally:
                    _audio.unsubscribe(subscriber)
                recording = _recordings.save_audio(
                    bytes(pcm), frequency, _audio_mode, duration
                )
            else:
                if _stream is None:
                    recording_status.set_text("RTL-SDR unavailable")
                    return
                inbox: queue.Queue[np.ndarray] = queue.Queue(maxsize=32)
                start = time.monotonic()

                def listener(block: np.ndarray) -> None:
                    try:
                        inbox.put_nowait(block.copy())
                    except queue.Full:
                        inbox.get_nowait()
                        inbox.put_nowait(block.copy())

                _stream.add_listener(listener)
                blocks: list[np.ndarray] = []
                deadline = time.monotonic() + duration
                try:
                    while time.monotonic() < deadline and not stop.is_set():
                        try:
                            blocks.append(await asyncio.to_thread(inbox.get, True, 0.2))
                        except queue.Empty:
                            continue
                        elapsed = min(duration, time.monotonic() - start)
                        recording_status.set_text(
                            f"Recording IQ {elapsed:.0f}/{duration}s"
                        )
                finally:
                    _stream.remove_listener(listener)
                recording = _recordings.save_iq(blocks, frequency, duration)
            render_recordings()
            recording_status.set_text(f"Saved {recording.name}")
        finally:
            if capturing:
                stop_audio_capture()
            _record_task = None
            _record_stop = None
            record_button.text = "Record"

    async def toggle_record() -> None:
        global _record_task, _record_stop
        if _record_task is not None and not _record_task.done():
            if _record_stop is not None:
                _record_stop.set()
            recording_status.set_text("Stopping…")
            return
        _record_stop = asyncio.Event()
        _record_task = asyncio.create_task(run_record(record_kind.value, _record_stop))
        record_button.text = "Stop"

    async def start_replay(item) -> None:
        global _replay_iq, _replay_index, _replay_name, _replay_center
        path = _recordings.path(item.name)
        if path is None:
            return
        match = re.search(r"_(\d+\.\d+)_iq_", item.name)
        _replay_center = float(match.group(1)) * 1e6 if match else ADS_B_MHZ * 1e6
        _replay_iq = await asyncio.to_thread(np.load, path)
        _replay_index = 0
        _replay_name = item.name
        replay_status.set_text(f"Replaying {item.name} at {_replay_center / 1e6:.6f} MHz")

    def stop_replay() -> None:
        global _replay_iq, _replay_index, _replay_name
        _replay_iq = None
        _replay_index = 0
        _replay_name = None
        replay_status.set_text("IQ replay stopped")

    async def advance_replay() -> None:
        global _replay_index
        if _replay_iq is None:
            return
        _replay_index += BLOCK_SIZE
        if _replay_index >= len(_replay_iq):
            stop_replay()
            replay_status.set_text("IQ replay finished")

    async def start_stop(stop) -> None:
        audio_mode_select.value = stop.mode
        set_audio_mode(stop.mode)
        set_band_selection(stop.band)
        await apply_band(stop.band, frequency=stop.frequency_mhz, waterfall=waterfall)
        guide_label.set_text(
            f"{stop.title}: {stop.description} Tip: {stop.tip}"
        )

    async def use_candidate(candidate: Candidate) -> None:
        if candidate.mode is not None:
            audio_mode_select.value = candidate.mode
            set_audio_mode(candidate.mode)
        await set_frequency(candidate.frequency_mhz)
        guide_label.set_text(
            f"{candidate.service} near {candidate.frequency_mhz:.3f} MHz. "
            f"Suggested mode: {candidate.mode or 'no audio decode'}."
        )

    async def tune_noaa(frequency_mhz: float) -> None:
        set_band_selection("NOAA APT 137–138")
        await apply_band("NOAA APT 137–138", frequency=frequency_mhz)
        audio_mode_select.value = "FM"
        set_audio_mode("FM")
        apt_status.set_text(
            f"Tuned {frequency_mhz:.4f} MHz · record 30 s of audio, then decode it."
        )

    async def tune_fm(frequency_mhz: float) -> None:
        set_band_selection("FM 88–108")
        await apply_band("FM 88–108", frequency=frequency_mhz)
        audio_mode_select.value = "FM"
        set_audio_mode("FM")
        rds_status.set_text(
            f"Tuned {frequency_mhz:.1f} MHz · capture 10 s of IQ to read RDS."
        )

    def render_finder_results(candidates: list[Candidate]) -> None:
        finder_column.clear()
        with finder_column:
            if not candidates:
                ui.label("No candidates yet").classes("text-sm text-grey")
                return
            for candidate in candidates:
                mode = candidate.mode or "data"
                ui.chip(
                    f"{candidate.frequency_mhz:.6f} MHz · {candidate.strength_db:.0f} dB · "
                    f"{candidate.service} · {mode}",
                    icon="bolt",
                    on_click=lambda _, c=candidate: use_candidate(c),
                )

    async def run_scan() -> None:
        global _scanning
        try:
            if _stream is None:
                finder_status.set_text("RTL-SDR unavailable")
                return
            original = _frequency
            low, high = BANDS[band_select.value]
            steps = min(80, max(1, int(high - low) + 1))
            peaks: list[tuple[float, float]] = []
            for index in range(steps):
                if not _scanning:
                    break
                frequency = low + ((index + 0.5) * (high - low) / steps)
                _tuner.value = round(frequency, 6)
                _tuner.update()
                try:
                    await tune(frequency)
                    deadline = time.monotonic() + 1.0
                    while (
                        _stream is not None
                        and _stream.latest is None
                        and time.monotonic() < deadline
                    ):
                        await asyncio.sleep(0.02)
                    block = _stream.latest if _stream is not None else None
                    if block is None:
                        continue
                    mhz, db = spectrum(
                        block,
                        _stream.center_freq,
                        _stream.sample_rate,
                        max_points=WATERFALL_WIDTH,
                    )
                    peaks.extend(find_peaks(mhz, db))
                except Exception as error:  # noqa: BLE001 - keep scan UI responsive
                    finder_status.set_text(f"Scan error: {error}")
                    break
                finder_status.set_text(f"Scanned {index + 1}/{steps} steps")

            candidates = rank_candidates(peaks)
            render_finder_results(candidates)
            finder_status.set_text(
                f"Found {len(candidates)} candidates"
                if candidates
                else "No clear peaks found"
            )
            if _frequency == original:
                await set_frequency(original)
        finally:
            _scanning = False
            scan_button.text = "Find signals"

    async def toggle_scan() -> None:
        global _scanning
        if _scanning:
            _scanning = False
            finder_status.set_text("Scan stopped")
            scan_button.text = "Find signals"
            return
        if _stream is None:
            finder_status.set_text("RTL-SDR unavailable")
            return
        _scanning = True
        scan_button.text = "Stop scan"
        asyncio.create_task(run_scan())

    def _on_tab_change(value: str) -> None:
        global _aircraft_active
        _aircraft_active = value == "aircraft"
        if _tracker is not None:
            _tracker.enabled = _aircraft_active

    with ui.row().classes("w-full relative items-center justify-center"):
        segmented_tabs = SegmentedTabs(
            options=[
                ("spectrum", "Spectrum"),
                ("aircraft", "Aircraft"),
                ("decode", "Decode"),
            ],
            value="spectrum",
            on_change=_on_tab_change,
            aria_label="Dashboard sections",
        )
        segmented_tabs.build()
        segmented_tabs.update()
        theme_button = ui.button(icon="brightness_6", on_click=toggle_theme).classes(
            "absolute right-0"
        ).props('round aria-label="Toggle dark mode" title="Toggle dark mode"')
    # Plain panels avoid Quasar's animated keep-alive queue: clicks switch the
    # visible section immediately, and timers read segmented_tabs.value.
    with ui.element("div").classes("ghosdr-panels w-full"):
        with ui.element("div").classes("ghosdr-panel w-full flex flex-col").props(
            'data-ghosdr-panel="spectrum" data-ghosdr-active="true"'
        ):
            with ui.row().classes("dashboard-grid"):
                with ui.column().classes("dashboard-main"):
                    with ui.card().classes("panel-card w-full"):
                        ui.label("Start here").classes("panel-title")
                        guide_label = ui.label(
                            "Pick a guided stop to tune, set its mode, and learn what to listen for."
                        ).classes("muted")
                        with ui.row().classes("button-row"):
                            for stop in GUIDE_STOPS:
                                ui.chip(
                                    stop.title,
                                    icon="school",
                                    on_click=lambda _, s=stop: start_stop(s),
                                )

                    with ui.card().classes("panel-card visual-card w-full"):
                        with ui.row().classes("visual-head"):
                            ui.label("Live spectrum").classes("panel-title")
                            ui.label("RTL-SDR · waterfall").classes("muted")
                        with ui.column().classes("visual-body"):
                            spectrum_view = SpectrumView().classes("w-full h-80")
                            waterfall = Waterfall().classes("w-full h-80")

                    with ui.card().classes("panel-card w-full tuning-card"):
                        with ui.row().classes("w-full items-center justify-between gap-3"):
                            ui.label("Tuning").classes("panel-title")
                            with ui.row().classes("gap-2 flex-wrap justify-end"):
                                install_driver_button = ui.button(
                                    "Install USB driver",
                                    icon="usb",
                                    on_click=install_usb_driver,
                                ).classes("accent-btn")
                                install_driver_button.tooltip(driver.driver_help())
                                install_driver_button.set_visibility(False)
                                status = ui.label(_status).classes("status-pill")
                                freq_label = ui.label().classes(
                                    "status-pill status-pill--strong"
                                )

                        def refresh_status() -> None:
                            status.set_text(_status)
                            install_driver_button.set_visibility(
                                _device_state == "driver-missing"
                            )

                        ui.timer(0.5, refresh_status)

                        _tuner = CustomSlider(
                            minimum=_band_min,
                            maximum=_band_max,
                            step=0.000001,
                            value=_frequency,
                            on_change=lambda v: on_frequency_change(
                                SimpleNamespace(value=v, sender="slider")
                            ),
                            accent_color=_volume_color,
                            aria_label="Frequency",
                        )
                        _tuner.build().classes("tuning-slider")

                        with ui.row().classes("button-row justify-center w-full"):
                            for label, delta in (
                                ("−10 kHz", -10_000),
                                ("−1 kHz", -1_000),
                                ("−100 Hz", -100),
                                ("+100 Hz", 100),
                                ("+1 kHz", 1_000),
                                ("+10 kHz", 10_000),
                            ):
                                ui.button(
                                    label, on_click=lambda _, d=delta: fine_tune(d)
                                ).classes("slider-btn")

                        with ui.row().classes("tuning-fields w-full"):
                            band_select = ui.select(
                                list(BANDS), value=_INITIAL_BAND, on_change=on_band_change
                            ).classes("flex-1 min-w-0")
                            _frequency_input = CustomNumber(
                                "Frequency (MHz)",
                                value=_frequency,
                                minimum=_band_min,
                                maximum=_band_max,
                                step=0.000001,
                                precision=6,
                                on_change=on_frequency_change,
                            ).build().classes("flex-1 min-w-0")
                            def on_band_plan_change(value=None) -> None:
                                spectrum_view.props["show_bands"] = bool(value)

                            band_plan_toggle = TactileToggle(
                                label="Band plan overlay",
                                value=False,
                                on_change=on_band_plan_change,
                            )
                            band_plan_toggle.build()

                with ui.column().classes("dashboard-side"):
                    def save_signal() -> None:
                        _bookmarks.add(_frequency, mode=_audio_mode)
                        render_bookmarks()

                    async def retune_bookmark(bookmark) -> None:
                        audio_mode_select.value = bookmark.mode
                        set_audio_mode(bookmark.mode)
                        band = _band_for(bookmark.frequency_mhz)
                        if band is not None:
                            set_band_selection(band)
                            await apply_band(band, frequency=bookmark.frequency_mhz)
                        else:
                            await set_frequency(bookmark.frequency_mhz)

                    def remove_bookmark(index: int) -> None:
                        _bookmarks.remove(index)
                        render_bookmarks()

                    def render_bookmarks() -> None:
                        saved_column.clear()
                        with saved_column:
                            if not _bookmarks.items:
                                ui.label("No saved signals").classes("muted")
                            for index, bookmark in enumerate(_bookmarks.items):
                                ui.chip(
                                    f"{bookmark.frequency_mhz:.6f} MHz · {bookmark.mode}",
                                    icon="radio",
                                    on_click=lambda _, b=bookmark: retune_bookmark(b),
                                    removable=True,
                                    on_value_change=(
                                        lambda event, i=index: remove_bookmark(i)
                                        if not event.value
                                        else None
                                    ),
                                )

                    with ui.card().classes("panel-card w-full"):
                        ui.label("Audio").classes("panel-title")
                        audio_mode_select = ui.select(
                            ["FM", "AM", "USB", "LSB", "CW"],
                            value=_audio_mode,
                            label="Audio mode",
                            on_change=lambda e: set_audio_mode(e.value),
                        ).classes("w-full side-select")
                        _listen_toggle = TactileToggle(
                            label="Listen",
                            value=_listen_requested,
                            on_change=lambda checked: set_listen(checked),
                        )
                        _listen_toggle.build()
                        volume_label = ui.label(
                            f"Volume {round(_volume * 100)}%"
                        ).classes("text-sm")
                        # Custom volume control shared with the frequency tuner.
                        _volume_slider = CustomSlider(
                            minimum=0,
                            maximum=100,
                            step=1,
                            value=_volume * 100,
                            on_change=set_volume,
                            accent_color=_volume_color,
                            aria_label="Volume",
                        )
                        _volume_slider.build()
                        level_label = ui.label("Audio level 0%").classes("text-sm")
                        browser_audio = BrowserAudio()
                        browser_audio.props["enabled"] = _listen_requested
                        browser_audio.update()
                        _browser_audio = browser_audio
                        _browser_audios[client.id] = browser_audio
                        _listen_toggles[client.id] = _listen_toggle

                        def unregister_views() -> None:
                            _unregister_client_views(client.id)

                        client.on_delete(unregister_views)

                    with ui.card().classes("panel-card w-full"):
                        ui.label("Signal finder").classes("panel-title")
                        scan_button = ui.button(
                            "Find signals", on_click=toggle_scan
                        ).classes("accent-btn")
                        finder_status = ui.label(
                            "Scans the selected band in capped 1 MHz steps."
                        ).classes("muted")
                        finder_column = ui.column().classes("w-full")
                        render_finder_results([])

                    with ui.card().classes("panel-card w-full"):
                        ui.label("Saved signals").classes("panel-title")
                        ui.button("Save signal", on_click=save_signal).classes("accent-btn")
                        saved_column = ui.column().classes("w-full")
                        render_bookmarks()

                    with ui.card().classes("panel-card w-full"):
                        ui.label("Signal meter").classes("panel-title")
                        meter_label = ui.label("Signal -- dBFS · SNR -- dB").classes("text-sm")
                        meter_progress = ui.linear_progress(
                            value=0, show_value=False
                        ).classes("w-full")
                        gain_hint_label = ui.label("Waiting for RTL-SDR").classes("muted")
                        gain_select = ui.select(
                            ["Auto"],
                            value="Auto",
                            label="Gain",
                            on_change=lambda event: apply_gain(event.value),
                        ).classes("w-full side-select")
                        ui.timer(0.2, update_meter)

                    with ui.card().classes("panel-card w-full"):
                        ui.label("Recordings").classes("panel-title")
                        record_kind = ui.select(
                            ["Audio 30s", "IQ 10s"], value="Audio 30s", label="Capture"
                        ).classes("w-full side-select")
                        with ui.row().classes("button-row"):
                            record_button = ui.button(
                                "Record", on_click=toggle_record
                            ).classes("accent-btn")
                            ui.button("Stop replay", on_click=stop_replay)
                        recording_status = ui.label(
                            "Audio requires Listen. IQ is raw 2 MS/s and makes large files."
                        ).classes("muted")
                        replay_status = ui.label(
                            "IQ replay uses the saved center frequency."
                        ).classes("muted")
                        recordings_column = ui.column().classes("w-full")
                        ui.timer(0.033, advance_replay)

            async def update_spectrum() -> None:
                if segmented_tabs.value != "spectrum":
                    return
                cached = _cached_spectrum()
                if cached is None:
                    return
                mhz, db, center_hz = cached
                # A canvas redraw is cheap; keep the trace and absolute MHz axis
                # live during a drag instead of deferring Plotly WebGL work.
                spectrum_view.props["values"] = reduce_db(db, SPECTRUM_WIDTH).tolist()
                spectrum_view.props["min"] = float(mhz[0])
                spectrum_view.props["max"] = float(mhz[-1])
                spectrum_view.props["center"] = center_hz / 1e6
                band = band_select.value or ""
                if band != spectrum_view.props.get("selected_band"):
                    spectrum_view.props["selected_band"] = band

            async def update_waterfall() -> None:
                if segmented_tabs.value != "spectrum":
                    return
                cached = _cached_spectrum()
                if cached is None:
                    return
                mhz, db, center_hz = cached
                waterfall.props["rows"] = reduce_db(db, WATERFALL_WIDTH).tolist()
                waterfall.props["min"] = float(mhz[0])
                waterfall.props["max"] = float(mhz[-1])
                waterfall.props["center"] = center_hz / 1e6

            # ~30 FPS: both canvas views redraw from the same cached FFT block.
            ui.timer(0.033, update_spectrum)
            ui.timer(0.033, update_waterfall)
            ui.timer(
                0.2,
                lambda: level_label.set_text(
                    f"Audio level {round(_audio.level * 100) if _audio else 0}%"
                ),
            )
            ui.timer(
                0.2,
                lambda: freq_label.set_text(
                    f"Tuned {(_stream.center_freq / 1e6) if _stream else ADS_B_MHZ:.6f} MHz"
                ),
            )

        with ui.element("div").classes(
            "ghosdr-panel w-full flex flex-col"
        ).props(
            'data-ghosdr-panel="aircraft" data-ghosdr-active="false"'
        ), ui.card().classes("panel-card w-full"):
            ui.label("Aircraft tracker").classes("panel-title")
            with ui.row().classes("button-row"):
                ui.button("Tune 1090 MHz", on_click=tune_adsb).classes("accent-btn")
            aircraft_label = ui.label("Aircraft 0 tracked · 0 positioned").classes(
                "text-sm"
            )
            aircraft_plot = ui.plotly(_aircraft_map_figure([])).classes("w-full h-80")
            aircraft_table = ui.table(
                columns=_AIRCRAFT_COLUMNS, rows=[]
            ).classes("w-full")

            async def update_aircraft() -> None:
                if segmented_tabs.value != "aircraft":
                    return
                records = _tracker.aircraft if _tracker is not None else []
                aircraft_label.set_text(
                    f"Aircraft {len(records)} tracked · "
                    f"{sum(record['latitude'] is not None for record in records)} positioned"
                )
                aircraft_table.rows = _aircraft_rows(records)
                aircraft_table.update()
                aircraft_plot.update_figure(_aircraft_map_figure(records))

            ui.timer(1.0, update_aircraft)

        with ui.element("div").classes(
            "ghosdr-panel w-full flex flex-col"
        ).props(
            'data-ghosdr-panel="decode" data-ghosdr-active="false"'
        ), ui.row().classes("decode-grid"):
            with ui.card().classes("panel-card w-full"):
                ui.label("NOAA APT weather images").classes("panel-title")
                ui.label(
                    "Tune a satellite, then record and decode 30 s of audio here."
                ).classes("muted")
                with ui.row().classes("button-row"):
                    for label, frequency in (
                        ("NOAA 15 · 137.620", 137.62),
                        ("NOAA 18 · 137.9125", 137.9125),
                        ("NOAA 19 · 137.100", 137.1),
                    ):
                        ui.chip(
                            label,
                            icon="satellite",
                            on_click=lambda _, f=frequency: tune_noaa(f),
                        )
                apt_record_button = ui.button(
                    "Record + decode 30 s", on_click=toggle_apt_record
                ).classes("accent-btn")
                apt_status = ui.label("No image decoded yet").classes("text-sm")
                apt_image = ui.image().classes("w-full decoded-image")
                ui.label(
                    "The image scrolls one line at a time as the satellite passes; partial passes show partial images."
                ).classes("muted")
                ui.label("Saved NOAA recordings").classes("panel-title")
                apt_column = ui.column().classes("w-full")

                ui.label("NOAA pass tracker").classes("panel-title")
                ui.label(
                    "Predict passes from cached TLEs; pass recordings tune with Doppler compensation."
                ).classes("muted")
                saved_location = _locations.get()
                with ui.row().classes("tuning-fields w-full"):
                    lat_input = ui.number(
                        "Latitude",
                        value=saved_location.latitude if saved_location else None,
                        step=0.1,
                        precision=4,
                    ).classes("flex-1 min-w-0")
                    lon_input = ui.number(
                        "Longitude",
                        value=saved_location.longitude if saved_location else None,
                        step=0.1,
                        precision=4,
                    ).classes("flex-1 min-w-0")
                with ui.row().classes("button-row"):
                    ui.button("Save location", on_click=save_location).classes(
                        "accent-btn"
                    )
                    ui.button("Use browser location", on_click=use_browser_location)
                    ui.button("Refresh TLEs", on_click=refresh_tles)
                    ui.button("Record best pass", on_click=record_best_pass)
                pass_status = ui.label(
                    "Set your location to see upcoming NOAA passes."
                    if saved_location is None
                    else "Loading pass predictions…"
                ).classes("text-sm")
                pass_column = ui.column().classes("w-full")
                ui.timer(60.0, refresh_passes)

            with ui.card().classes("panel-card w-full"):
                ui.label("FM RDS station text").classes("panel-title")
                ui.label(
                    "Tune a broadcast station, then capture IQ: the 57 kHz subcarrier carries station text and type."
                ).classes("muted")
                with ui.row().classes("button-row"):
                    for label, frequency in (
                        ("FM 88.0", 88.0),
                        ("FM 98.0", 98.0),
                        ("FM 107.9", 107.9),
                    ):
                        ui.chip(
                            label,
                            icon="radio",
                            on_click=lambda _, f=frequency: tune_fm(f),
                        )
                ui.button("Decode live 10 s", on_click=decode_rds_live).classes(
                    "accent-btn"
                )
                rds_status = ui.label("No RDS decoded yet").classes("text-sm")
                rds_pi = ui.label("PI —").classes("text-sm font-bold")
                rds_ps = ui.label("Station —").classes("text-lg font-bold")
                rds_pty = ui.label("Type —").classes("text-sm")
                rds_rt = ui.label("Radio text —").classes("text-sm")
        render_recordings()
        render_apt_recordings()
        asyncio.create_task(refresh_passes())


async def apply_band(
    name: str, *, frequency: float | None = None, waterfall=None
) -> None:
    """Switch the band limits and tune in one controlled write.

    Passing ``frequency`` avoids a midpoint tune followed by a second tune to
    the requested frequency. Two quick writes make the number input echo its
    values back out of order, which used to ping-pong between the two values.
    """
    global _band_min, _band_max, _band_name
    _band_name = name
    _band_min, _band_max = BANDS[name]
    _tuner.props["min"] = _band_min
    _tuner.props["max"] = _band_max
    _frequency_input.props["min"] = _band_min
    _frequency_input.props["max"] = _band_max
    if waterfall is not None:
        waterfall.props['rows'] = []
    target = (min(_band_min, _band_max) + max(_band_min, _band_max)) / 2
    if frequency is not None:
        target = frequency
    # One write through set_frequency keeps the slider, number input and
    # authoritative frequency from drifting apart.
    await set_frequency(target)


async def on_band_change(event) -> None:
    # NiceGUI also fires change handlers for programmatic value assignments.
    if event.value is None or event.value == _band_name:
        return
    await apply_band(event.value)


def _is_stale_number_echo(event, frequency: float) -> bool:
    """Return True only for an echo of a just-written number-input value."""
    global _suppress_number_echo
    if _frequency_input is None or getattr(event, "sender", None) is not _frequency_input:
        return False
    if _suppress_number_echo:
        _suppress_number_echo = False
        return True
    now = time.monotonic()
    while _frequency_echoes and now - _frequency_echoes[0][1] > 0.15:
        _frequency_echoes.popleft()
    for index, (value, _) in enumerate(_frequency_echoes):
        if value == frequency:
            del _frequency_echoes[index]
            return True
    return False


async def set_frequency(frequency: float, *, from_slider: bool = False) -> None:
    """Single funnel for frequency changes from any input method.

    Slider drags already paint the number input locally in the browser. Writing
    the server value back would race with that local paint and make the number
    box lag behind (or jump backwards), so slider-origin changes skip it.
    """
    global _frequency, _suppress_number_echo
    frequency = round(min(max(frequency, _band_min), _band_max), 6)
    _frequency = frequency
    _tuner.value = frequency  # the slider's value setter repaints it
    if _frequency_input is not None and not from_slider:
        _frequency_echoes.append((frequency, time.monotonic()))
        _suppress_number_echo = True
        try:
            _frequency_input.value = frequency
        finally:
            _suppress_number_echo = False
    schedule_tune(frequency)


async def on_frequency_change(event) -> None:
    """Handle genuine user edits; ignore echoes of our own syncs."""
    global _scanning, _slider_input_at
    if event.value is None:
        return
    try:
        frequency = float(event.value)
    except (TypeError, ValueError):
        return
    sender = getattr(event, "sender", None)
    now = time.monotonic()
    if sender == "slider":
        _slider_input_at = now
    # Consume our own echoes first so stale markers never linger, even if the
    # event is also a duplicate of a slider-driven number update.
    if _is_stale_number_echo(event, frequency):
        return
    if (
        _frequency_input is not None
        and sender is _frequency_input
        and now - _slider_input_at < 0.15
    ):
        # The slider mirrors its value into the number input in the browser;
        # that generated change must not race the real slider event.
        return
    if frequency == _frequency:
        return
    _scanning = False
    if sender == "slider":
        await set_frequency(frequency, from_slider=True)
    else:
        await set_frequency(frequency)


async def fine_tune(delta_hz: int) -> None:
    global _scanning
    _scanning = False
    await set_frequency(_frequency + delta_hz / 1e6)


def main() -> None:
    app.on_startup(ensure_stream)
    app.on_shutdown(shutdown)
    configured_port = os.getenv("GHOSDR_PORT")
    native = os.getenv("GHOSDR_NATIVE", "1").lower() not in {"0", "false", "no"}
    if native and not sys.platform.startswith("darwin"):
        # PySide6 is bundled for Linux and Windows. Select it explicitly so
        # pywebview never probes GTK/WebKit on Linux or WebView2 on Windows.
        os.environ.setdefault("PYWEBVIEW_GUI", "qt")
    ui.run(
        title="ghosdr",
        reload=False,
        root=build_ui,
        native=native,
        port=int(configured_port) if configured_port else None,
        dark=None,  # follow the OS preference so the Warm stone scheme can switch
    )
