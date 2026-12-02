import asyncio
import sys
import threading
import time
from unittest.mock import AsyncMock, patch

import numpy as np
import pytest

from ghosdr.device.stream import SampleStream


class FakeSdr:
    sample_rate = 0
    center_freq = 0
    gain: float | str = "auto"
    gain_values: tuple[float, ...] = ()

    def read_samples(self, block_size: int) -> np.ndarray:
        return np.zeros(block_size, dtype=np.complex64)

    def close(self) -> None:
        pass


class SerializedSdr(FakeSdr):
    """Fake dongle that records whether native calls from threads overlap."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._active = 0
        self._center_freq = 0
        self.overlapped = False
        self.read_started = threading.Event()

    def _enter(self) -> None:
        with self._guard:
            self._active += 1
            if self._active > 1:
                self.overlapped = True

    def _leave(self) -> None:
        with self._guard:
            self._active -= 1

    @property
    def center_freq(self) -> int:
        return self._center_freq

    @center_freq.setter
    def center_freq(self, value: int) -> None:
        self._enter()
        try:
            time.sleep(0.01)
            self._center_freq = int(value)
        finally:
            self._leave()

    def read_samples(self, block_size: int) -> np.ndarray:
        self._enter()
        try:
            self.read_started.set()
            time.sleep(0.03)
            return np.zeros(block_size, dtype=np.complex64)
        finally:
            self._leave()

    def close(self) -> None:
        self._enter()
        try:
            time.sleep(0.01)
        finally:
            self._leave()


def test_sample_stream() -> None:
    async def run() -> SampleStream:
        stream = SampleStream(FakeSdr(), block_size=16)
        await stream.start()
        await asyncio.sleep(0.05)
        await stream.stop()
        return stream

    stream = asyncio.run(run())
    assert stream.latest is not None
    assert len(stream.latest) == 16


def test_sample_stream_notifies_listener() -> None:
    seen: list[np.ndarray] = []

    async def run() -> None:
        stream = SampleStream(FakeSdr(), block_size=16)
        stream.add_listener(lambda block: seen.append(block.copy()))
        await stream.start()
        await asyncio.sleep(0.05)
        await stream.stop()

    asyncio.run(run())
    assert seen
    assert all(len(block) == 16 for block in seen)


def test_tune_skips_same_frequency() -> None:
    async def run() -> None:
        sdr = FakeSdr()
        sdr.center_freq = 1_090_000_000
        stream = SampleStream(sdr, block_size=16)
        with patch.object(stream, "_pause", new_callable=AsyncMock) as pause:
            await stream.tune(1_090_000_000)
            pause.assert_not_awaited()

    asyncio.run(run())


def test_sample_stream_exposes_gain_controls() -> None:
    sdr = FakeSdr()
    sdr.gain_values = (0.0, 12.0, 24.0)
    sdr.gain = 12.0
    stream = SampleStream(sdr, block_size=16)

    async def run() -> None:
        await stream.set_gain(24.0)

    assert stream.gain == 12.0
    assert stream.gain_values == (0.0, 12.0, 24.0)
    asyncio.run(run())
    assert sdr.gain == 24.0


def test_sample_stream_supports_multiple_listeners() -> None:
    stream = SampleStream(FakeSdr(), block_size=16)
    first = lambda block: None
    second = lambda block: None
    stream.add_listener(first)
    stream.add_listener(second)
    assert stream._listeners == {first, second}

    stream.remove_listener(second)
    assert stream._listeners == {first}


def test_read_failure_notifies_owner() -> None:
    errors: list[Exception] = []

    class FailingSdr(FakeSdr):
        def read_samples(self, block_size: int) -> np.ndarray:
            raise OSError("unplugged")

    async def run() -> SampleStream:
        stream = SampleStream(
            FailingSdr(), block_size=16, on_error=errors.append
        )
        await stream.start()
        await asyncio.sleep(0.05)
        await stream.stop()
        return stream

    stream = asyncio.run(run())
    assert stream.failed is True
    assert isinstance(stream.error, OSError)
    assert errors
    assert stream.latest is None


def test_native_device_calls_are_serialized() -> None:
    sdr = SerializedSdr()

    async def run() -> None:
        stream = SampleStream(sdr, block_size=16)
        await stream.start()
        await asyncio.to_thread(sdr.read_started.wait, 1.0)
        await stream.tune(1_091_000_000)
        await stream.stop()

    asyncio.run(run())
    assert sdr.overlapped is False
    assert sdr.center_freq == 1_091_000_000


def test_tune_updates_cached_center_frequency() -> None:
    sdr = FakeSdr()
    sdr.center_freq = 1_090_000_000
    stream = SampleStream(sdr, block_size=16)

    async def run() -> None:
        with (
            patch.object(stream, "_pause", new_callable=AsyncMock),
            patch.object(stream, "start", new_callable=AsyncMock),
        ):
            await stream.tune(1_091_000_000)

    asyncio.run(run())
    assert stream.center_freq == 1_091_000_000


class FlakyTuneSdr(FakeSdr):
    """Tune setter that fails with LIBUSB_ERROR_PIPE a fixed number of times."""

    def __init__(self, failures: int, *, errno: int = -9) -> None:
        self.failures = failures
        self.errno = errno
        self.attempts = 0
        self.close_calls = 0
        self._center_freq = 1_090_000_000

    @property
    def center_freq(self) -> int:
        return self._center_freq

    @center_freq.setter
    def center_freq(self, value: int) -> None:
        self.attempts += 1
        if self.attempts <= self.failures:
            raise OSError(self.errno, "pipe error")
        self._center_freq = int(value)

    def close(self) -> None:
        self.close_calls += 1


def test_tune_retries_transient_pipe_errors() -> None:
    sdr = FlakyTuneSdr(failures=2)

    async def run() -> SampleStream:
        stream = SampleStream(sdr, block_size=16)
        await stream.tune(1_091_000_000)
        await stream.stop()
        return stream

    stream = asyncio.run(run())

    assert sdr.attempts == 3
    assert stream.failed is False
    assert stream.center_freq == 1_091_000_000
    assert sdr.close_calls == 1


class StreamingTuneSdr(FlakyTuneSdr):
    """Flaky tune setter that also records reader thread activity."""

    def __init__(self, failures: int) -> None:
        super().__init__(failures)
        self.read_calls = 0
        self.read_started = threading.Event()

    def read_samples(self, block_size: int) -> np.ndarray:
        self.read_calls += 1
        self.read_started.set()
        time.sleep(0.001)
        return np.zeros(block_size, dtype=np.complex64)


def test_tune_pauses_and_restarts_reader_after_pipe_error() -> None:
    sdr = StreamingTuneSdr(failures=1)

    async def run() -> SampleStream:
        stream = SampleStream(sdr, block_size=16)
        await stream.start()
        assert await asyncio.to_thread(sdr.read_started.wait, 1.0)
        first_thread = stream._thread

        await stream.tune(1_091_000_000)

        assert stream._thread is not None
        assert stream._thread is not first_thread
        assert stream._thread.is_alive()
        reads_after_tune = sdr.read_calls
        await asyncio.sleep(0.05)
        assert sdr.read_calls > reads_after_tune
        await stream.stop()
        return stream

    stream = asyncio.run(run())

    assert stream.failed is False
    assert stream.center_freq == 1_091_000_000
    assert sdr.attempts == 2


class ConcurrencySensitiveTuneSdr(FakeSdr):
    """Rejects control writes while the reader thread is running."""

    def __init__(self) -> None:
        self._center_freq = 1_090_000_000
        self.attempts = 0
        self.close_calls = 0
        self.read_started = threading.Event()
        self.reader_active = None

    @property
    def center_freq(self) -> int:
        return self._center_freq

    @center_freq.setter
    def center_freq(self, value: int) -> None:
        self.attempts += 1
        if self.reader_active is not None and self.reader_active():
            raise OSError(-9, "pipe error")
        self._center_freq = int(value)

    def read_samples(self, block_size: int) -> np.ndarray:
        self.read_started.set()
        time.sleep(0.001)
        return np.zeros(block_size, dtype=np.complex64)

    def close(self) -> None:
        self.close_calls += 1


def test_tune_pre_pauses_after_first_streaming_pipe_error() -> None:
    sdr = ConcurrencySensitiveTuneSdr()

    async def run() -> SampleStream:
        stream = SampleStream(sdr, block_size=16)
        sdr.reader_active = lambda: stream._thread is not None
        await stream.start()
        assert await asyncio.to_thread(sdr.read_started.wait, 1.0)

        await stream.tune(1_091_000_000)
        assert sdr.attempts == 2
        assert stream._thread is not None

        await stream.tune(1_092_000_000)
        assert sdr.attempts == 3
        assert stream._thread is not None
        assert stream._thread.is_alive()
        await stream.stop()
        return stream

    stream = asyncio.run(run())

    assert stream.failed is False
    assert stream.center_freq == 1_092_000_000


def test_persistent_pipe_error_while_streaming_skips_close() -> None:
    errors: list[Exception] = []
    sdr = StreamingTuneSdr(failures=99)

    async def run() -> SampleStream:
        stream = SampleStream(
            sdr, block_size=16, on_error=errors.append
        )
        await stream.start()
        assert await asyncio.to_thread(sdr.read_started.wait, 1.0)

        with pytest.raises(OSError) as raised:
            await stream.tune(1_091_000_000)

        assert raised.value.errno == -9
        assert stream._thread is None
        await stream.stop()
        return stream

    stream = asyncio.run(run())

    assert sdr.attempts == 3
    assert stream.failed is True
    assert errors
    assert sdr.close_calls == 0


def test_tune_gives_up_and_skips_unsafe_close() -> None:
    errors: list[Exception] = []
    sdr = FlakyTuneSdr(failures=99)

    async def run() -> SampleStream:
        stream = SampleStream(
            sdr, block_size=16, on_error=errors.append
        )
        with pytest.raises(OSError) as raised:
            await stream.tune(1_091_000_000)
        assert raised.value.errno == -9
        await stream.stop()
        return stream

    stream = asyncio.run(run())

    assert sdr.attempts == 3
    assert stream.failed is True
    assert errors
    assert sdr.close_calls == 0


def test_tune_does_not_retry_other_errors() -> None:
    sdr = FlakyTuneSdr(failures=1, errno=-1)

    async def run() -> SampleStream:
        stream = SampleStream(sdr, block_size=16)
        with pytest.raises(OSError):
            await stream.tune(1_091_000_000)
        await stream.stop()
        return stream

    stream = asyncio.run(run())

    assert sdr.attempts == 1
    assert stream.failed is True
    assert sdr.close_calls == 1


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="Linux-only workaround"
)
def test_real_pyrtlsdr_tune_failure_does_not_native_close(monkeypatch) -> None:
    import rtlsdr.rtlsdr as native_rtlsdr

    from ghosdr.device._compat import RtlSdr

    closed: list[object] = []
    monkeypatch.setattr(
        native_rtlsdr.librtlsdr, "rtlsdr_set_sample_rate", lambda dev_p, rate: 0
    )
    monkeypatch.setattr(
        native_rtlsdr.librtlsdr,
        "rtlsdr_get_sample_rate",
        lambda dev_p: 2_000_000,
    )
    monkeypatch.setattr(
        native_rtlsdr.librtlsdr,
        "rtlsdr_get_center_freq",
        lambda dev_p: 1_090_000_000,
    )
    monkeypatch.setattr(
        native_rtlsdr.librtlsdr, "rtlsdr_get_tuner_gain", lambda dev_p: 120
    )
    monkeypatch.setattr(
        native_rtlsdr.librtlsdr, "rtlsdr_set_center_freq", lambda dev_p, freq: -9
    )
    monkeypatch.setattr(
        native_rtlsdr.librtlsdr,
        "rtlsdr_close",
        lambda dev_p: closed.append(dev_p),
    )

    sdr = RtlSdr.__new__(RtlSdr)
    sdr.dev_p = "device"
    sdr.device_opened = True

    async def run() -> SampleStream:
        stream = SampleStream(sdr, block_size=16)
        with pytest.raises(OSError) as raised:
            await stream.tune(1_091_000_000)
        assert raised.value.errno == -9
        await stream.stop()
        return stream

    stream = asyncio.run(run())

    assert stream.failed is True
    assert closed == []
    assert sdr.device_opened is True
