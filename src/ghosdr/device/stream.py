import asyncio
import logging
import threading
from collections.abc import Callable

import numpy as np

from ._compat import RtlSdr, close_device

SAMPLE_RATE = 2_000_000
_LIBUSB_ERROR_PIPE = -9
_TUNE_ATTEMPTS = 3
_TUNE_RETRY_DELAY = 0.05
_LOGGER = logging.getLogger(__name__)


class SampleStream:
    """Reads IQ blocks on a thread; keeps only the newest block."""

    def __init__(
        self,
        sdr: RtlSdr,
        block_size: int = 65536,
        *,
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        self._sdr = sdr
        self._block_size = block_size
        self.on_error = on_error
        self._latest: np.ndarray | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._closed = False
        self._failed = False
        self._error: Exception | None = None
        self._skip_close = False
        # Some USB host controllers reject control transfers while the bulk
        # reader is active. Once that shows up, pause the reader before each
        # later tune instead of paying for a guaranteed failed attempt.
        self._tune_needs_pause = False
        self._tune_lock = asyncio.Lock()
        # librtlsdr/libusb are not safe to call concurrently from multiple
        # threads. The reader, tuner, gain setter and close all share this lock.
        self._device_lock = threading.RLock()
        self._listeners: set[Callable[[np.ndarray], None]] = set()
        with self._device_lock:
            sdr.sample_rate = SAMPLE_RATE
            # Cache device properties so UI timers cannot query an unplugged
            # dongle.
            self._sample_rate = float(sdr.sample_rate)
            self._center_freq = float(sdr.center_freq)
            self._gain: float | str = getattr(sdr, "gain", "auto")
            self._gain_values = tuple(getattr(sdr, "gain_values", ()) or ())

    @property
    def sample_rate(self) -> float:
        return self._sample_rate

    @property
    def center_freq(self) -> float:
        return self._center_freq

    @property
    def failed(self) -> bool:
        return self._failed

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def latest(self) -> np.ndarray | None:
        return self._latest

    @property
    def error(self) -> Exception | None:
        return self._error

    @property
    def gain(self) -> float | str:
        return self._gain

    @property
    def gain_values(self) -> tuple[float, ...]:
        return self._gain_values

    async def set_gain(self, gain: float | str) -> None:
        if self._closed or self._failed:
            return
        async with self._tune_lock:
            if self._closed or self._failed:
                return
            try:
                await asyncio.to_thread(self._set_gain, gain)
            except Exception as error:
                self._fail(error)
                raise
            self._gain = gain

    def _set_gain(self, gain: float | str) -> None:
        with self._device_lock:
            self._sdr.gain = gain

    def add_listener(self, listener: Callable[[np.ndarray], None]) -> None:
        """Register a callback for every IQ block."""
        self._listeners.add(listener)

    def remove_listener(self, listener: Callable[[np.ndarray], None]) -> None:
        """Unregister a previously added callback."""
        self._listeners.discard(listener)

    async def start(self) -> None:
        if self._closed or self._failed:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event = threading.Event()
        self._thread = threading.Thread(
            target=self._read, daemon=True, name="ghosdr-sdr"
        )
        self._thread.start()

    async def tune(self, frequency_hz: int) -> None:
        """Retune, pausing the reader only when the host USB stack needs it.

        The old pause/reset/restart cycle cost ~100 ms per tune and left a hole
        in the IQ/PCM stream, which made tuning and audio sound stalled. An
        rtl-sdr control write is normally safe while the bulk endpoint is
        streaming. Some USB stacks stall that control transfer, so retry a
        pipe error once with the reader paused. Once that happens, pause before
        later tunes so they do not repeat the failed attempt.
        """
        if self._closed or self._failed:
            return
        frequency_hz = int(frequency_hz)
        if self._center_freq == frequency_hz:
            return
        async with self._tune_lock:
            if self._closed or self._failed:
                return
            paused = False
            last_error: Exception | None = None
            if self._tune_needs_pause:
                _LOGGER.debug("Pausing reader before tune after a pipe error")
                paused = await self._pause_for_tune(None)
                if self._closed or self._failed:
                    return
            for attempt in range(_TUNE_ATTEMPTS):
                if attempt == 1 and not paused:
                    _LOGGER.warning(
                        "RTL-SDR tune stalled while streaming; "
                        "retrying with the reader paused"
                    )
                    paused = await self._pause_for_tune(last_error)
                    if self._closed or self._failed:
                        return
                try:
                    await asyncio.to_thread(self._set_center_freq, frequency_hz)
                except Exception as error:
                    last_error = error
                    if self._is_retryable_tune_error(error):
                        self._tune_needs_pause = True
                        if attempt + 1 < _TUNE_ATTEMPTS:
                            _LOGGER.warning(
                                "Transient RTL-SDR tune error (%s); retrying",
                                error,
                            )
                            await asyncio.sleep(
                                _TUNE_RETRY_DELAY * (attempt + 1)
                            )
                            if self._closed or self._failed:
                                return
                            continue
                        # librtlsdr's close path can segfault after a pipe
                        # error, so leave the handle for the process to reap.
                        self._skip_close = True
                    self._fail(error)
                    raise
                else:
                    self._center_freq = float(frequency_hz)
                    self._latest = None
                    if paused:
                        await self.start()
                    return

    @staticmethod
    def _is_retryable_tune_error(error: Exception) -> bool:
        return getattr(error, "errno", None) == _LIBUSB_ERROR_PIPE

    def _set_center_freq(self, frequency_hz: int) -> None:
        with self._device_lock:
            self._sdr.center_freq = frequency_hz

    async def stop(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            async with self._tune_lock:
                await self._pause()
                if self._skip_close:
                    _LOGGER.warning(
                        "Skipping native RTL-SDR close after a USB pipe error"
                    )
                else:
                    await asyncio.to_thread(self._close)
        except Exception:
            _LOGGER.debug("Error while closing RTL-SDR", exc_info=True)

    def _close(self) -> None:
        with self._device_lock:
            close_device(self._sdr)

    async def _pause(self) -> bool:
        thread = self._thread
        if thread is None:
            return False
        self._stop_event.set()
        await asyncio.to_thread(thread.join, 5.0)
        if thread.is_alive():
            raise RuntimeError("SDR read thread did not stop")
        self._thread = None
        return True

    async def _pause_for_tune(self, last_error: Exception | None) -> bool:
        try:
            return await self._pause()
        except Exception as pause_error:
            # The pipe error is why we tried to pause. Keep it as the device
            # failure so the close path stays safe.
            failure = last_error if last_error is not None else pause_error
            self._skip_close = True
            self._fail(failure)
            raise failure from pause_error

    def _fail(self, error: Exception) -> None:
        """Record a device failure once and notify the owner."""
        if self._failed:
            return
        self._failed = True
        self._error = error
        self._latest = None
        if getattr(error, "errno", None) == _LIBUSB_ERROR_PIPE:
            # pyrtlsdr's close is a no-op on Linux, but avoid our own native
            # close too: librtlsdr can segfault after a USB pipe error.
            self._skip_close = True
        # Stop the reader immediately so it cannot keep using a failed device.
        self._stop_event.set()
        if self.on_error is not None:
            try:
                self.on_error(error)
            except Exception:
                _LOGGER.exception("RTL-SDR error callback failed")

    def _read(self) -> None:
        while not self._stop_event.is_set():
            try:
                with self._device_lock:
                    if self._stop_event.is_set():
                        return
                    block = self._sdr.read_samples(self._block_size)
            except Exception as error:  # noqa: BLE001 - unplug surfaces here
                if not self._closed and not self._stop_event.is_set():
                    self._fail(error)
                return
            self._latest = block
            for listener in tuple(self._listeners):
                try:
                    listener(block)
                except Exception:
                    _LOGGER.exception("IQ block listener failed; removing it")
                    self._listeners.discard(listener)
