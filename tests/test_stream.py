import asyncio
from unittest.mock import AsyncMock, patch

import numpy as np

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
