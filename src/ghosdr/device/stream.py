import asyncio
import logging
import threading
from collections.abc import Callable

import numpy as np

from ._compat import RtlSdr

SAMPLE_RATE = 2_000_000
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
        """Retune without stopping the reader thread.

        The old pause/reset/restart cycle cost ~100 ms per tune and left a hole
        in the IQ/PCM stream, which made tuning and audio sound stalled. An
        rtl-sdr control write is safe while the bulk endpoint is streaming.
        """
        if self._closed or self._failed:
            return
        frequency_hz = int(frequency_hz)
        if self._center_freq == frequency_hz:
            return
        async with self._tune_lock:
            if self._closed or self._failed:
                return
            try:
                await asyncio.to_thread(self._set_center_freq, frequency_hz)
            except Exception as error:
                self._fail(error)
                raise
            self._center_freq = float(frequency_hz)
            self._latest = None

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
                await asyncio.to_thread(self._close)
        except Exception:
            _LOGGER.debug("Error while closing RTL-SDR", exc_info=True)

    def _close(self) -> None:
        with self._device_lock:
            self._sdr.close()

    async def _pause(self) -> None:
        if self._thread is None:
            return
        self._stop_event.set()
        await asyncio.to_thread(self._thread.join, 5.0)
        if self._thread.is_alive():
            raise RuntimeError("SDR read thread did not stop")
        self._thread = None

    def _fail(self, error: Exception) -> None:
        """Record a device failure once and notify the owner."""
        if self._failed:
            return
        self._failed = True
        self._error = error
        self._latest = None
        # A failed native call may already have closed the device (pyrtlsdr
        # does that on a negative tune result). Stop the reader immediately so
        # it cannot keep reading freed memory.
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
