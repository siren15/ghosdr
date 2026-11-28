"""Regression tests for frequency control synchronization."""
import asyncio
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

main = importlib.import_module("ghosdr.main")


class FakeTuner:
    def __init__(self, low: float, high: float, value: float) -> None:
        self.props = {"min": low, "max": high, "step": 0.000001}
        self.value = value
        self.updates = 0

    def update(self) -> None:  # pragma: no cover - only called by a real slider
        self.updates += 1


class FakeNumber:
    def __init__(self, value: float) -> None:
        self.value = value
        self.props: dict[str, float] = {}
        self.updates = 0

    def update(self) -> None:
        self.updates += 1


def test_volume_slider_does_not_write_frequency(monkeypatch: pytest.MonkeyPatch) -> None:
    number = FakeNumber(99.0)
    monkeypatch.setattr(main, "_frequency_input", number)
    seen: list[float] = []
    slider = main.CustomSlider(
        minimum=0, maximum=100, step=1, value=50, on_change=seen.append
    )

    asyncio.run(slider._handle_input(SimpleNamespace(args=["42"])))

    assert seen == [42.0]
    assert number.value == 99.0


def test_slider_edit_does_not_push_stale_number_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tuner = FakeTuner(1080.0, 1100.0, 1090.0)
    number = FakeNumber(1090.0)
    scheduled: list[float] = []
    monkeypatch.setattr(main, "_tuner", tuner)
    monkeypatch.setattr(main, "_frequency_input", number)
    monkeypatch.setattr(main, "_band_min", 1080.0)
    monkeypatch.setattr(main, "_band_max", 1100.0)
    monkeypatch.setattr(main, "_scanning", True)
    monkeypatch.setattr(main, "schedule_tune", scheduled.append)

    asyncio.run(
        main.on_frequency_change(SimpleNamespace(value=1091.5, sender="slider"))
    )

    assert tuner.value == 1091.5
    assert number.value == 1090.0  # painted locally in the browser
    assert scheduled == [1091.5]
    assert main._scanning is False


def test_set_frequency_syncs_both_controls_without_stopping_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tuner = FakeTuner(1080.0, 1100.0, 1090.0)
    number = FakeNumber(1090.0)
    scheduled: list[float] = []
    monkeypatch.setattr(main, "_tuner", tuner)
    monkeypatch.setattr(main, "_frequency_input", number)
    monkeypatch.setattr(main, "_band_min", 1080.0)
    monkeypatch.setattr(main, "_band_max", 1100.0)
    monkeypatch.setattr(main, "_scanning", True)
    monkeypatch.setattr(main, "schedule_tune", scheduled.append)

    asyncio.run(main.set_frequency(1091.1234567))

    assert tuner.value == 1091.123457
    assert number.value == 1091.123457
    assert scheduled == [1091.123457]
    assert main._scanning is True


def test_apply_band_updates_ranges_and_values(monkeypatch: pytest.MonkeyPatch) -> None:
    tuner = FakeTuner(1080.0, 1100.0, 1090.0)
    number = FakeNumber(1090.0)
    monkeypatch.setattr(main, "_tuner", tuner)
    monkeypatch.setattr(main, "_frequency_input", number)
    monkeypatch.setattr(main, "schedule_tune", lambda _: None)

    asyncio.run(main.apply_band("NOAA APT 137–138"))

    assert tuner.props["min"] == number.props["min"] == 137.0
    assert tuner.props["max"] == number.props["max"] == 138.0
    assert tuner.value == number.value == 137.5
    assert main._band_name == "NOAA APT 137–138"


def test_apply_band_can_tune_directly(monkeypatch: pytest.MonkeyPatch) -> None:
    tuner = FakeTuner(1080.0, 1100.0, 1090.0)
    number = FakeNumber(1090.0)
    monkeypatch.setattr(main, "_tuner", tuner)
    monkeypatch.setattr(main, "_frequency_input", number)
    monkeypatch.setattr(main, "schedule_tune", lambda _: None)

    asyncio.run(main.apply_band("NOAA APT 137–138", frequency=137.62))

    assert tuner.props["min"] == number.props["min"] == 137.0
    assert tuner.props["max"] == number.props["max"] == 138.0
    assert tuner.value == number.value == 137.62


def test_band_echo_does_not_retune_to_midpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    apply_band = AsyncMock()
    monkeypatch.setattr(main, "_band_name", "NOAA APT 137–138")
    monkeypatch.setattr(main, "apply_band", apply_band)

    asyncio.run(main.on_band_change(SimpleNamespace(value="NOAA APT 137–138")))
    apply_band.assert_not_awaited()

    asyncio.run(main.on_band_change(SimpleNamespace(value="FM 88–108")))
    apply_band.assert_awaited_once_with("FM 88–108")


def test_frequency_echo_does_not_override_user_edit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_frequency = AsyncMock()
    monkeypatch.setattr(main, "_frequency", 137.5)
    monkeypatch.setattr(main, "_scanning", True)
    monkeypatch.setattr(main, "set_frequency", set_frequency)

    asyncio.run(main.on_frequency_change(SimpleNamespace(value=137.5)))
    set_frequency.assert_not_awaited()
    assert main._scanning is True

    asyncio.run(main.on_frequency_change(SimpleNamespace(value=137.62)))
    set_frequency.assert_awaited_once_with(137.62)
    assert main._scanning is False


def test_stale_frequency_echo_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    number = SimpleNamespace()
    set_frequency = AsyncMock()
    main._frequency_echoes.clear()
    monkeypatch.setattr(main, "_frequency_input", number)
    monkeypatch.setattr(main, "_frequency", 137.62)
    monkeypatch.setattr(main, "_scanning", True)
    monkeypatch.setattr(main, "set_frequency", set_frequency)
    main._frequency_echoes.append((137.5, main.time.monotonic()))

    asyncio.run(
        main.on_frequency_change(SimpleNamespace(value=137.5, sender=number))
    )

    set_frequency.assert_not_awaited()
    assert main._scanning is True
    assert not main._frequency_echoes


def test_tune_leaves_ui_state_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    number = FakeNumber(1090.0)
    stream = SimpleNamespace(tune=AsyncMock())
    monkeypatch.setattr(main, "_frequency_input", number)
    monkeypatch.setattr(main, "_stream", stream)

    asyncio.run(main.tune(1091.0))

    assert number.value == 1090.0
    stream.tune.assert_awaited_once_with(1_091_000_000)


def test_segmented_tabs_markup_and_selection() -> None:
    selected: list[str] = []
    tabs = main.SegmentedTabs(
        options=[("spectrum", "Spectrum"), ("aircraft", "Aircraft")],
        value="spectrum",
        on_change=selected.append,
    )

    html = tabs._html()

    assert 'role="radiogroup"' in html
    assert 'data-value="spectrum"' in html
    assert 'aria-checked="true"' in html
    assert html.count('aria-checked="false"') == 1
    assert html.count('tabindex="-1"') == 1

    asyncio.run(tabs._handle_select(SimpleNamespace(args="aircraft")))

    assert tabs.value == "aircraft"
    assert selected == ["aircraft"]


def test_segmented_tabs_ignores_unknown_selection() -> None:
    tabs = main.SegmentedTabs(
        options=[("spectrum", "Spectrum")], value="spectrum", on_change=lambda _: None
    )

    asyncio.run(tabs._handle_select(SimpleNamespace(args="missing")))

    assert tabs.value == "spectrum"


def test_tactile_toggle_markup_and_click() -> None:
    changes: list[bool] = []
    toggle = main.TactileToggle(label="Listen", value=False, on_change=changes.append)

    html = toggle._html()

    assert 'role="switch"' in html
    assert 'aria-checked="false"' in html
    assert 'aria-label="Listen"' in html
    assert '<span class="tactile-thumb"></span>' in html

    asyncio.run(toggle._handle_click(SimpleNamespace(args=True)))

    assert toggle.value is True
    assert changes == [True]


def test_tactile_toggle_accepts_nicegui_boolean_strings() -> None:
    changes: list[bool] = []
    toggle = main.TactileToggle(label="Overlay", value=False, on_change=changes.append)

    asyncio.run(toggle._handle_click(SimpleNamespace(args=["true"])))
    assert toggle.value is True
    assert changes == [True]

    asyncio.run(toggle._handle_click(SimpleNamespace(args=["false"])))
    assert toggle.value is False
    assert changes == [True, False]


def test_tactile_toggle_ignores_invalid_events() -> None:
    changes: list[bool] = []
    toggle = main.TactileToggle(label="Overlay", value=False, on_change=changes.append)

    asyncio.run(toggle._handle_click(SimpleNamespace(args=["maybe"])))

    assert toggle.value is False
    assert changes == []


def test_set_listen_syncs_tactile_toggle(monkeypatch: pytest.MonkeyPatch) -> None:
    toggle = SimpleNamespace(value=False)
    monkeypatch.setattr(main, "_listen_toggle", toggle)
    monkeypatch.setattr(main, "_listen_requested", False)
    monkeypatch.setattr(main, "_browser_audio", None)
    monkeypatch.setattr(main, "_audio", None)
    monkeypatch.setattr(main, "_status", "")

    main.set_listen(True)

    assert toggle.value is True
    assert main._listen_requested is True


class FakeAudio:
    def __init__(self) -> None:
        self.starts = 0
        self.stops = 0

    def start(self) -> None:
        self.starts += 1

    def stop(self) -> None:
        self.stops += 1


def test_audio_capture_does_not_enable_listen(monkeypatch: pytest.MonkeyPatch) -> None:
    audio = FakeAudio()
    toggle = SimpleNamespace(value=False)
    browser = SimpleNamespace(props={"enabled": False}, update=lambda: None)
    monkeypatch.setattr(main, "_audio", audio)
    monkeypatch.setattr(main, "_audio_capture_count", 0)
    monkeypatch.setattr(main, "_listen_requested", False)
    monkeypatch.setattr(main, "_listen_toggle", toggle)
    monkeypatch.setattr(main, "_browser_audio", browser)

    main.start_audio_capture()

    assert audio.starts == 1
    assert main._listen_requested is False
    assert toggle.value is False
    assert browser.props["enabled"] is False

    main.stop_audio_capture()

    assert audio.stops == 1
    assert main._audio_capture_count == 0


def test_audio_capture_keeps_requested_listen(monkeypatch: pytest.MonkeyPatch) -> None:
    audio = FakeAudio()
    monkeypatch.setattr(main, "_audio", audio)
    monkeypatch.setattr(main, "_audio_capture_count", 0)
    monkeypatch.setattr(main, "_listen_requested", True)

    main.start_audio_capture()
    main.stop_audio_capture()

    assert audio.starts == 1
    assert audio.stops == 0
    assert main._audio_capture_count == 0
