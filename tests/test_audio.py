import threading
import time

import numpy as np

from ghosdr.audio import (
    _AM_CHANNEL,
    _CW_ENVELOPE,
    _FM_CHANNEL,
    _SSB_AUDIO,
    _SSB_CHANNEL,
    AUDIO_RATE,
    AudioStreamer,
    am_audio,
    cw_audio,
    fm_audio,
    ssb_audio,
)
from ghosdr.device.stream import SAMPLE_RATE


class FakeStream:
    def __init__(self) -> None:
        self.listeners: set = set()

    def add_listener(self, listener) -> None:
        self.listeners.add(listener)

    def remove_listener(self, listener) -> None:
        self.listeners.discard(listener)


def _iq() -> np.ndarray:
    phase = 2 * np.pi * 0.01 * np.arange(8192)
    return (0.2 * np.exp(1j * phase)).astype(np.complex64)


def test_fm_audio_resamples_and_keeps_state() -> None:
    iq = _iq()
    samples, zi, last_phase = fm_audio(iq)
    assert samples.dtype == np.float32
    assert np.isfinite(samples).all()
    assert abs(len(samples) - len(iq) * AUDIO_RATE / SAMPLE_RATE) <= 1
    assert zi.shape == (_FM_CHANNEL.shape[0], 2)

    more, _, _ = fm_audio(iq, zi=zi, last_phase=last_phase)
    assert len(more) == len(samples)


def test_am_audio_resamples_and_keeps_state() -> None:
    iq = _iq()
    samples, zi = am_audio(iq)
    assert samples.dtype == np.float32
    assert np.isfinite(samples).all()
    assert np.max(np.abs(samples)) <= 1
    assert abs(len(samples) - len(iq) * AUDIO_RATE / SAMPLE_RATE) <= 1
    assert zi.shape == (_AM_CHANNEL.shape[0], 2)

    more, _ = am_audio(iq, zi=zi)
    assert len(more) == len(samples)


def test_ssb_audio_resamples_and_keeps_state() -> None:
    iq = _iq()
    samples, zi, audio_zi, gain = ssb_audio(iq)
    assert samples.dtype == np.float32
    assert np.isfinite(samples).all()
    assert abs(len(samples) - len(iq) * AUDIO_RATE / SAMPLE_RATE) <= 1
    assert zi.shape == (_SSB_CHANNEL.shape[0], 2)
    assert audio_zi.shape == (_SSB_AUDIO.shape[0], 2)
    assert gain > 0

    more, _, _, _ = ssb_audio(iq, zi=zi, audio_zi=audio_zi, gain=gain)
    assert len(more) == len(samples)


def test_ssb_demodulates_tone_frequency() -> None:
    t = np.arange(SAMPLE_RATE) / SAMPLE_RATE
    for iq in (
        np.exp(1j * 2 * np.pi * 1000 * t),
        np.exp(-1j * 2 * np.pi * 1000 * t),
    ):
        samples, *_ = ssb_audio(iq.astype(np.complex64))
        spectrum = np.abs(np.fft.rfft(samples * np.hanning(len(samples))))
        peak = np.fft.rfftfreq(len(samples), 1 / AUDIO_RATE)[np.argmax(spectrum)]
        assert abs(peak - 1000) < 20


def test_cw_audio_resamples_and_keeps_state() -> None:
    iq = _iq()
    samples, zi, envelope_zi, gain, phase = cw_audio(iq)
    assert samples.dtype == np.float32
    assert np.isfinite(samples).all()
    assert abs(len(samples) - len(iq) * AUDIO_RATE / SAMPLE_RATE) <= 1
    assert envelope_zi.shape == (_CW_ENVELOPE.shape[0], 2)

    more, _, _, _, _ = cw_audio(
        iq, zi=zi, envelope_zi=envelope_zi, gain=gain, phase=phase
    )
    assert len(more) == len(samples)


def test_cw_audio_outputs_600_hz_tone() -> None:
    samples, *_ = cw_audio(np.ones(SAMPLE_RATE, dtype=np.complex64))
    spectrum = np.abs(np.fft.rfft(samples * np.hanning(len(samples))))
    peak = np.fft.rfftfreq(len(samples), 1 / AUDIO_RATE)[np.argmax(spectrum)]
    assert abs(peak - 600) < 20


def test_streamer_supports_ssb_and_cw() -> None:
    stream = FakeStream()
    streamer = AudioStreamer(stream, volume=0.5)
    subscriber = streamer.subscribe()
    streamer.start()
    for mode in ("USB", "LSB", "CW"):
        streamer.set_mode(mode)
        for listener in stream.listeners:
            listener(_iq())
        chunk = subscriber.get(timeout=2)
        assert np.frombuffer(chunk, dtype=np.float32).size > 0
    streamer.stop()


def test_streamer_broadcasts_volume_adjusted_pcm() -> None:
    stream = FakeStream()
    streamer = AudioStreamer(stream, volume=0.5)
    subscriber = streamer.subscribe()
    streamer.start()
    assert streamer.enabled

    for listener in stream.listeners:
        listener(_iq())
    chunk = subscriber.get(timeout=2)
    samples = np.frombuffer(chunk, dtype=np.float32)
    assert samples.size > 0
    assert np.max(np.abs(samples)) <= 0.5
    assert streamer.level > 0

    streamer.stop()
    assert not streamer.enabled
    assert subscriber.get_nowait() is None


def test_streamer_demodulates_off_sdr_thread(monkeypatch) -> None:
    stream = FakeStream()
    streamer = AudioStreamer(stream, volume=0.5)
    processed = threading.Event()

    def slow_process(iq: np.ndarray) -> None:
        time.sleep(0.05)
        processed.set()

    monkeypatch.setattr(streamer, "_process_block", slow_process)
    streamer.start()

    listener = next(iter(stream.listeners))
    started = time.perf_counter()
    listener(_iq())
    elapsed = time.perf_counter() - started

    # The SDR callback must only enqueue; a 50 ms demod cannot delay it.
    assert elapsed < 0.02
    assert processed.wait(2)
    streamer.stop()


def test_retune_does_not_drop_pcm_block() -> None:
    stream = FakeStream()
    streamer = AudioStreamer(stream, volume=0.5)
    subscriber = streamer.subscribe()
    streamer.start()
    listener = next(iter(stream.listeners))

    listener(_iq())
    assert subscriber.get(timeout=2)

    streamer.on_retune()
    listener(_iq())
    chunk = subscriber.get(timeout=2)
    assert np.frombuffer(chunk, dtype=np.float32).size > 0

    streamer.stop()
