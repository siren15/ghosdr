import struct

import numpy as np
import pytest
from scipy.signal import resample_poly

from ghosdr.apt import LINE_PIXELS, decode_apt, to_png


def _sample_audio(levels: tuple[float, ...]) -> np.ndarray:
    sync = np.array([-1, -1, 1, 1] * 7 + [-1] * 8)
    rows = []
    for level in levels:
        pixels = np.full(LINE_PIXELS, level)
        pixels[: sync.size] = np.where(sync > 0, 0.9, 0.1)
        rows.append(np.repeat(pixels, 5))
    envelope = resample_poly(np.concatenate(rows), 30, 13)
    time = np.arange(envelope.size) / 48_000
    carrier = np.sin(2 * np.pi * 2_400 * time)
    return ((0.35 + 0.65 * envelope) * carrier).astype(np.float32)


def test_decode_apt_finds_lines_and_brightness() -> None:
    audio = _sample_audio((0.2, 0.3, 0.4, 0.5, 0.6, 0.7))

    image = decode_apt(audio, 48_000)

    assert image.ndim == 2
    assert image.shape[1] == LINE_PIXELS
    assert image.shape[0] >= 3
    means = image[-3:, 100:2000].mean(axis=1)
    assert np.all(np.diff(means) > 20)


def test_apt_png_header_matches_image() -> None:
    image = decode_apt(_sample_audio((0.3, 0.5, 0.7)), 48_000)

    png = to_png(image)

    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert struct.unpack(">II", png[16:24]) == (image.shape[1], image.shape[0])


def test_decode_apt_rejects_noise() -> None:
    noise = np.random.default_rng(1).normal(size=96_000).astype(np.float32)

    with pytest.raises(ValueError, match="No APT sync"):
        decode_apt(noise, 48_000)
