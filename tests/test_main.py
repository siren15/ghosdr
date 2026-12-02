import asyncio
import importlib
from unittest.mock import AsyncMock, patch

import numpy as np
from fastapi.testclient import TestClient

from ghosdr.recorder import Recorder

main = importlib.import_module("ghosdr.main")


class FakeSdr:
    sample_rate = 0
    center_freq = 0

    def stream(self, block_size: int):
        async def blocks():
            while True:
                yield np.zeros(block_size, dtype=np.complex64)
                await asyncio.sleep(0.01)

        return blocks()

    async def stop(self) -> None:
        pass

    def close(self) -> None:
        pass


def test_stream_connects_once() -> None:
    async def run() -> None:
        main._stream = None
        main._connect_task = None
        with (
            patch.object(main, "SDRController") as controller,
            patch.object(main.SampleStream, "start", new=_fake_start),
        ):
            controller.return_value.connect_to_device.return_value = FakeSdr()
            await main.ensure_stream()
            await main.ensure_stream()
            await asyncio.sleep(0)
            assert controller.return_value.connect_to_device.call_count == 1

        assert main._tracker is not None
        main._stream = None
        main._audio = None
        main._tracker = None
        main._connect_task = None

    asyncio.run(run())


def test_set_listen_defers_until_audio_exists() -> None:
    main._audio = None
    main._listen_requested = False
    main.set_listen(True)
    assert main._listen_requested
    assert "will start" in main._status

    fake_audio = FakeAudio()
    main._audio = fake_audio
    main.set_listen(False)
    assert not main._listen_requested
    assert fake_audio.stopped == 1

    main._audio = None
    main._listen_requested = False


def test_listen_requested_before_connect_starts_audio() -> None:
    async def run() -> None:
        main._stream = None
        main._audio = None
        main._connect_task = None
        main._listen_requested = True
        with (
            patch.object(main, "SDRController") as controller,
            patch.object(main.SampleStream, "start", new=_fake_start),
            patch.object(main, "AudioStreamer") as player,
        ):
            controller.return_value.connect_to_device.return_value = FakeSdr()
            await main.ensure_stream()
            await asyncio.sleep(0)
            assert player.return_value.start.called

        main._stream = None
        main._audio = None
        main._tracker = None
        main._listen_requested = False
        main._connect_task = None

    asyncio.run(run())


def test_schedule_tune_coalesces_rapid_changes() -> None:
    async def run() -> None:
        main._tune_request = None
        main._tune_task = None
        main._stream = object()
        with (
            patch.object(main, "_TUNE_DEBOUNCE", 0.01),
            patch.object(main, "tune", new_callable=AsyncMock) as tune_mock,
        ):
            for frequency in (1090.0, 1090.1, 1090.0005):
                main.schedule_tune(frequency)
            await asyncio.sleep(0.05)
            tune_mock.assert_awaited_once_with(1090.0005)

        if main._tune_task is not None:
            main._tune_task.cancel()
        main._tune_task = None
        main._tune_request = None
        main._stream = None

    asyncio.run(run())


def test_spectrum_figure_without_overlay_has_center_marker() -> None:
    figure = main._spectrum_figure([100.0, 101.0], [-80.0, -70.0], 100.5)

    assert len(figure["layout"]["shapes"]) == 1
    assert figure["layout"]["shapes"][0]["x0"] == 100.5
    assert figure["layout"]["annotations"] == []


def test_spectrum_figure_band_overlay_shows_visible_allocations() -> None:
    figure = main._spectrum_figure(
        [1089.5, 1090.5],
        [-80.0, -70.0],
        1090.0,
        show_bands=True,
        selected_band="ADS-B 1080–1100",
    )

    labels = [annotation["text"] for annotation in figure["layout"]["annotations"]]
    rectangles = [shape for shape in figure["layout"]["shapes"] if shape["type"] == "rect"]
    assert "ADS-B 1080–1100" in labels
    assert "FM 88–108" not in labels
    assert rectangles
    assert figure["layout"]["margin"]["t"] == 60


def test_current_iq_prefers_replay_when_active() -> None:
    main._replay_iq = np.ones(4, dtype=np.complex64)
    main._replay_index = 0
    main._replay_center = 1090e6

    block, center = main._current_iq()

    assert len(block) == 4
    assert center == 1090e6
    main._replay_iq = None
    main._replay_index = 0


def test_aircraft_table_and_map_helpers() -> None:
    record = {
        "icao": "406B90",
        "callsign": "EZY85MH",
        "altitude": 35000,
        "speed": 450,
        "track": 26.5,
        "latitude": 51.5,
        "longitude": -0.5,
        "last_seen": 0.0,
    }
    rows = main._aircraft_rows([record])
    assert rows[0]["altitude"] == "35,000 ft"
    assert rows[0]["speed"] == "450 kt"
    assert rows[0]["position"] == "51.500, -0.500"

    figure = main._aircraft_map_figure([record])
    assert figure["data"][0]["type"] == "scattermap"
    assert figure["data"][0]["lat"] == [51.5]
    assert figure["layout"]["map"]["center"]["lat"] == 51.5


class FakeAudio:
    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1


async def _fake_start(self) -> None:
    pass


async def _cancel_supervisor() -> None:
    if main._connect_task is not None:
        main._connect_task.cancel()
        try:
            await main._connect_task
        except asyncio.CancelledError:
            pass
    main._connect_task = None
    main._stream = None
    main._audio = None
    main._tracker = None
    main._listen_requested = False
    main._shutting_down = False
    main._device_state = ""


def test_supervisor_retries_until_device_appears() -> None:
    async def run() -> None:
        await _cancel_supervisor()
        with (
            patch.object(main, "SDRController") as controller,
            patch.object(main.SampleStream, "start", new=_fake_start),
            patch.object(main, "AudioStreamer"),
            patch.object(main, "_device_retry_seconds", 0.01),
        ):
            controller.return_value.connect_to_device.side_effect = [
                main.NoDeviceFound(),
                FakeSdr(),
            ]
            await main.ensure_stream()
            for _ in range(100):
                await asyncio.sleep(0.01)
                if main._stream is not None:
                    break
            assert main._stream is not None
            assert controller.return_value.connect_to_device.call_count == 2
        await _cancel_supervisor()

    asyncio.run(run())


def test_connection_error_detects_missing_driver_in_cause(monkeypatch) -> None:
    cause = OSError()
    cause.errno = -5
    monkeypatch.setattr(
        main.driver,
        "is_missing_driver",
        lambda error: getattr(error, "errno", None) == -5,
    )

    assert main._connection_error_is_missing_driver(cause) is True
    assert main._connection_error_is_missing_driver(main.UnableToConnect(0, cause))


def test_connect_once_reports_missing_driver() -> None:
    async def run() -> None:
        await _cancel_supervisor()
        cause = OSError()
        cause.errno = -5
        with (
            patch.object(main, "SDRController") as controller,
            patch.object(main.driver, "is_missing_driver", return_value=True),
        ):
            controller.return_value.connect_to_device.side_effect = (
                main.UnableToConnect(0, cause)
            )
            await main._connect_once(asyncio.Event())

        assert main._device_state == "driver-missing"
        assert "driver" in main._status
        await _cancel_supervisor()

    asyncio.run(run())


def test_stream_error_releases_and_reconnects() -> None:
    async def run() -> None:
        await _cancel_supervisor()
        browser = type(
            "Browser",
            (),
            {"props": {"enabled": True}, "update": lambda self: None},
        )()
        main._browser_audio = browser
        with (
            patch.object(main, "SDRController") as controller,
            patch.object(main.SampleStream, "start", new=_fake_start),
            patch.object(main, "AudioStreamer"),
            patch.object(main, "_device_retry_seconds", 0.01),
        ):
            controller.return_value.connect_to_device.side_effect = [FakeSdr(), FakeSdr()]
            await main.ensure_stream()
            for _ in range(100):
                await asyncio.sleep(0.01)
                if main._stream is not None:
                    break
            first = main._stream
            first.on_error(OSError("unplugged"))
            for _ in range(100):
                await asyncio.sleep(0.01)
                if main._stream is not None and main._stream is not first:
                    break
            assert main._stream is not first
            assert controller.return_value.connect_to_device.call_count == 2
            assert browser.props["enabled"] is False
        await _cancel_supervisor()
        main._browser_audio = None

    asyncio.run(run())


def test_remove_recording_file_stops_matching_replay(
    tmp_path, monkeypatch
) -> None:
    recorder = Recorder(tmp_path)
    recording = recorder.save_iq(
        [np.ones(8, dtype=np.complex64)], 1090.0, 10
    )
    monkeypatch.setattr(main, "_recordings", recorder)
    monkeypatch.setattr(main, "_replay_iq", np.ones(4, dtype=np.complex64))
    monkeypatch.setattr(main, "_replay_index", 4)
    monkeypatch.setattr(main, "_replay_name", recording.name)

    assert main.remove_recording_file(recording.name) is True
    assert recorder.items() == ()
    assert main._replay_iq is None
    assert main._replay_index == 0
    assert main._replay_name is None


def test_delete_recording_endpoint(tmp_path, monkeypatch) -> None:
    recorder = Recorder(tmp_path)
    recording = recorder.save_audio(
        np.zeros(8, dtype=np.float32).tobytes(), 98.0, "FM", 30
    )
    monkeypatch.setattr(main, "_recordings", recorder)
    client = TestClient(main.app)

    response = client.delete(f"/recordings/{recording.name}")
    missing = client.delete(f"/recordings/{recording.name}")

    assert response.status_code == 200
    assert response.json() == {"deleted": recording.name}
    assert missing.status_code == 404
    assert recorder.items() == ()
