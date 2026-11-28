"""FM/AM demodulation and PCM streaming for browser-side audio playback."""

from __future__ import annotations

import logging
import math
import queue
import threading
from typing import TYPE_CHECKING

import numpy as np
from scipy.signal import butter, resample_poly, sosfilt, sosfilt_zi

from ghosdr.device.stream import SAMPLE_RATE

if TYPE_CHECKING:
    from ghosdr.device.stream import SampleStream

_LOGGER = logging.getLogger(__name__)
AUDIO_RATE = 48_000
_FM_DEVIATION = 75_000

# The channel filters already band-limit the IQ far below the RTL-SDR sample
# rate, so the demodulators can decimate before doing phase/envelope work. That
# cuts a 65k-sample block from ~22 ms to ~8 ms, leaving enough headroom for the
# SDR reader to keep PCM flowing while the dongle is retuned.
_DECIMATION = 8
_DECIMATED_RATE = SAMPLE_RATE // _DECIMATION
_GCD = math.gcd(AUDIO_RATE, _DECIMATED_RATE)
_UP, _DOWN = AUDIO_RATE // _GCD, _DECIMATED_RATE // _GCD

_FM_CHANNEL = butter(5, 100_000, btype="low", fs=SAMPLE_RATE, output="sos")
_AM_CHANNEL = butter(5, 8_000, btype="low", fs=SAMPLE_RATE, output="sos")
_AM_AUDIO = butter(4, 6_000, btype="low", fs=AUDIO_RATE, output="sos")
_SSB_CHANNEL = butter(6, 3_000, btype="low", fs=SAMPLE_RATE, output="sos")
_SSB_AUDIO = butter(4, [300, 3_000], btype="band", fs=AUDIO_RATE, output="sos")
_CW_CHANNEL = butter(6, 250, btype="low", fs=SAMPLE_RATE, output="sos")
_CW_ENVELOPE = butter(4, 30, btype="low", fs=AUDIO_RATE, output="sos")
_CW_TONE_HZ = 600


def _to_audio(signal: np.ndarray) -> np.ndarray:
    """Resample an already decimated 250 kHz signal to 48 kHz."""
    return resample_poly(signal, _UP, _DOWN).astype(np.float32)


def _agc(signal: np.ndarray, gain: float) -> tuple[np.ndarray, float]:
    peak = float(np.max(np.abs(signal))) if signal.size else 0.0
    if not peak:
        return signal, gain
    target = min(0.6 / peak, 20.0)
    gain = target if gain <= 0 else 0.9 * gain + 0.1 * target
    return np.clip(signal * gain, -1, 1).astype(np.float32), gain


def fm_audio(
    iq: np.ndarray,
    sample_rate: float = SAMPLE_RATE,
    zi: np.ndarray | None = None,
    last_phase: float | None = None,
) -> tuple[np.ndarray, np.ndarray, float]:
    """Return 48 kHz audio, filter state, and final phase for one FM block."""
    if zi is None:
        zi = sosfilt_zi(_FM_CHANNEL).astype(np.complex128)
    filtered, next_zi = sosfilt(_FM_CHANNEL, iq, zi=zi)
    # The 100 kHz channel filter also anti-aliases this decimation. Block
    # sizes are multiples of eight, so phase stays continuous across blocks.
    decimated = filtered[::_DECIMATION]
    phase = np.unwrap(np.angle(decimated))
    deviation = np.diff(
        phase, prepend=phase[0] if last_phase is None else last_phase
    ) * (_DECIMATED_RATE / (2 * np.pi))
    audio = _to_audio(deviation)
    audio -= np.mean(audio)
    return np.clip(audio / _FM_DEVIATION, -1, 1).astype(np.float32), next_zi, phase[-1]


def am_audio(
    iq: np.ndarray,
    sample_rate: float = SAMPLE_RATE,
    zi: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Return 48 kHz audio and filter state for one AM block."""
    if zi is None:
        zi = sosfilt_zi(_AM_CHANNEL).astype(np.complex128)
    filtered, next_zi = sosfilt(_AM_CHANNEL, iq, zi=zi)
    audio = sosfilt(_AM_AUDIO, _to_audio(np.abs(filtered[::_DECIMATION])))
    audio -= np.mean(audio)
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if peak:
        audio *= 0.8 / peak
    return np.clip(audio, -1, 1).astype(np.float32), next_zi


def ssb_audio(
    iq: np.ndarray,
    zi: np.ndarray | None = None,
    audio_zi: np.ndarray | None = None,
    gain: float = 0.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """Demodulate USB/LSB by taking the real part of the tuned analytic signal."""
    if zi is None:
        zi = sosfilt_zi(_SSB_CHANNEL).astype(np.complex128)
    if audio_zi is None:
        audio_zi = sosfilt_zi(_SSB_AUDIO)

    filtered, next_zi = sosfilt(_SSB_CHANNEL, iq, zi=zi)
    audio, next_audio_zi = sosfilt(
        _SSB_AUDIO, _to_audio(np.real(filtered[::_DECIMATION])), zi=audio_zi
    )
    audio, gain = _agc(audio, gain)
    return audio, next_zi, next_audio_zi, gain


def cw_audio(
    iq: np.ndarray,
    zi: np.ndarray | None = None,
    envelope_zi: np.ndarray | None = None,
    gain: float = 0.0,
    phase: float = 0.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, float, float]:
    """Turn an on-frequency CW carrier into a 600 Hz audio tone."""
    if zi is None:
        zi = sosfilt_zi(_CW_CHANNEL).astype(np.complex128)
    if envelope_zi is None:
        envelope_zi = sosfilt_zi(_CW_ENVELOPE)

    filtered, next_zi = sosfilt(_CW_CHANNEL, iq, zi=zi)
    envelope, next_envelope_zi = sosfilt(
        _CW_ENVELOPE, _to_audio(np.abs(filtered[::_DECIMATION])), zi=envelope_zi
    )
    if envelope.size:
        envelope = np.clip(envelope - np.median(envelope), 0, None)
    envelope, gain = _agc(envelope, gain)
    samples = np.arange(envelope.size, dtype=np.float64)
    tone = np.sin(2 * np.pi * _CW_TONE_HZ * samples / AUDIO_RATE + phase)
    audio = np.clip(envelope * tone, -1, 1).astype(np.float32)
    next_phase = (
        phase + 2 * np.pi * _CW_TONE_HZ * envelope.size / AUDIO_RATE
    ) % (2 * np.pi)
    return audio, next_zi, next_envelope_zi, gain, next_phase


class AudioStreamer:
    """Broadcasts demodulated PCM to connected browsers.

    Demodulation runs on a dedicated worker so the RTL-SDR read loop never waits
    on 8-12 ms of DSP work. Keeping that loop at its natural ~33 ms cadence is
    essential: slower reads produce fewer PCM blocks than 48 kHz playback
    consumes, which drains the browser buffer and sounds like stutter.
    """

    _INPUT_QUEUE_SIZE = 4

    def __init__(
        self, stream: SampleStream, mode: str = "FM", volume: float = 0.5
    ) -> None:
        self._stream = stream
        self._mode = mode.upper()
        self._volume = max(0.0, min(1.0, volume))
        self._subscribers: set[queue.Queue[bytes | None]] = set()
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._input: queue.Queue[np.ndarray | None] = queue.Queue(
            maxsize=self._INPUT_QUEUE_SIZE
        )
        self._thread: threading.Thread | None = None
        self._level = 0.0
        self._enabled = False
        self._retune_pending = False
        self._reset_filters()

    def _reset_filters(self) -> None:
        self._fm_zi = sosfilt_zi(_FM_CHANNEL).astype(np.complex128)
        self._am_zi = sosfilt_zi(_AM_CHANNEL).astype(np.complex128)
        self._ssb_zi = sosfilt_zi(_SSB_CHANNEL).astype(np.complex128)
        self._ssb_audio_zi = sosfilt_zi(_SSB_AUDIO)
        self._ssb_gain = 0.0
        self._cw_zi = sosfilt_zi(_CW_CHANNEL).astype(np.complex128)
        self._cw_envelope_zi = sosfilt_zi(_CW_ENVELOPE)
        self._cw_gain = 0.0
        self._cw_phase = 0.0
        self._last_phase: float | None = None
        self._level = 0.0

    @property
    def enabled(self) -> bool:
        with self._state_lock:
            return self._enabled

    @property
    def mode(self) -> str:
        with self._state_lock:
            return self._mode

    @property
    def volume(self) -> float:
        with self._state_lock:
            return self._volume

    @property
    def level(self) -> float:
        with self._state_lock:
            return self._level

    def on_retune(self) -> None:
        """Reset demodulator memory on the next block without dropping audio."""
        with self._state_lock:
            self._retune_pending = True

    def set_mode(self, mode: str) -> None:
        mode = mode.upper()
        with self._state_lock:
            if mode == self._mode:
                return
            self._mode = mode
            self._reset_filters()

    def set_volume(self, volume: float) -> None:
        with self._state_lock:
            self._volume = max(0.0, min(1.0, volume))

    def subscribe(self) -> queue.Queue[bytes | None]:
        subscriber: queue.Queue[bytes | None] = queue.Queue(maxsize=64)
        with self._lock:
            self._subscribers.add(subscriber)
        return subscriber

    def unsubscribe(self, subscriber: queue.Queue[bytes | None]) -> None:
        with self._lock:
            self._subscribers.discard(subscriber)

    def start(self) -> None:
        with self._state_lock:
            if self._enabled:
                return
            self._reset_filters()
            self._enabled = True
            self._input = queue.Queue(maxsize=self._INPUT_QUEUE_SIZE)
            self._stream.add_listener(self._accept_block)
            self._thread = threading.Thread(
                target=self._work, daemon=True, name="ghosdr-audio"
            )
            self._thread.start()

    def stop(self) -> None:
        self._stream.remove_listener(self._accept_block)
        with self._state_lock:
            self._enabled = False
            self._retune_pending = False
        thread = self._thread
        self._thread = None
        if thread is not None and thread is not threading.current_thread():
            self._queue_input(None)
            thread.join(timeout=2.0)
        with self._lock:
            subscribers = tuple(self._subscribers)
            self._subscribers.clear()
        self._deliver(None, subscribers)

    def _queue_input(self, iq: np.ndarray | None) -> None:
        """Hand one IQ block to the worker without blocking the SDR reader."""
        try:
            self._input.put_nowait(iq)
        except queue.Full:
            try:
                self._input.get_nowait()
            except queue.Empty:
                return
            try:
                self._input.put_nowait(iq)
            except queue.Full:
                pass

    def _accept_block(self, iq: np.ndarray) -> None:
        """SDR-thread callback: enqueue only, never demodulate in place."""
        # Reading the flag without the state lock is deliberate: the demod
        # worker holds that lock for several milliseconds at a time, and the
        # SDR reader must never wait on it.
        if self._enabled:
            self._queue_input(iq)

    def _work(self) -> None:
        while True:
            iq = self._input.get()
            if iq is None:
                return
            with self._state_lock:
                if not self._enabled:
                    return
                self._process_block(iq)

    def _deliver(
        self, data: bytes | None, subscribers: tuple[queue.Queue[bytes | None], ...]
    ) -> None:
        for subscriber in subscribers:
            try:
                subscriber.put_nowait(data)
            except queue.Full:
                try:
                    subscriber.get_nowait()
                except queue.Empty:
                    continue
                try:
                    subscriber.put_nowait(data)
                except queue.Full:
                    pass

    def _on_block(self, iq: np.ndarray) -> None:
        """Compatibility helper for synchronous callers and diagnostics."""
        with self._state_lock:
            if self._enabled:
                self._process_block(iq)

    def _process_block(self, iq: np.ndarray) -> None:
        if self._retune_pending:
            # Reset decoder memory but keep the block: dropping it removed
            # ~33 ms of real-time audio for every tune and drained the browser
            # buffer. FM's first phase delta is zero after the reset, so this
            # does not add a click at the discontinuity.
            self._retune_pending = False
            self._reset_filters()
        try:
            if self._mode == "FM":
                samples, self._fm_zi, self._last_phase = fm_audio(
                    iq, zi=self._fm_zi, last_phase=self._last_phase
                )
            elif self._mode == "AM":
                samples, self._am_zi = am_audio(iq, zi=self._am_zi)
            elif self._mode in {"USB", "LSB"}:
                (
                    samples,
                    self._ssb_zi,
                    self._ssb_audio_zi,
                    self._ssb_gain,
                ) = ssb_audio(
                    iq,
                    zi=self._ssb_zi,
                    audio_zi=self._ssb_audio_zi,
                    gain=self._ssb_gain,
                )
            else:
                (
                    samples,
                    self._cw_zi,
                    self._cw_envelope_zi,
                    self._cw_gain,
                    self._cw_phase,
                ) = cw_audio(
                    iq,
                    zi=self._cw_zi,
                    envelope_zi=self._cw_envelope_zi,
                    gain=self._cw_gain,
                    phase=self._cw_phase,
                )
            audio = np.asarray(samples * self._volume, dtype=np.float32)
            self._level = float(np.max(np.abs(audio))) if audio.size else 0.0
            with self._lock:
                subscribers = tuple(self._subscribers)
            self._deliver(audio.tobytes(), subscribers)
        except Exception:
            _LOGGER.exception("Audio demodulation failed")
