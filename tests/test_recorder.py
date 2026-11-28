import wave

import numpy as np

from ghosdr.recorder import Recorder


def test_recorder_saves_audio_wav(tmp_path) -> None:
    recorder = Recorder(tmp_path)
    pcm = np.array([0.0, -1.0, 1.0], dtype=np.float32).tobytes()

    recording = recorder.save_audio(pcm, 98.0, "FM", 30)

    assert recording.kind == "audio"
    assert recording.duration_s == 30
    with wave.open(str(Recorder(tmp_path).path(recording.name)), "rb") as handle:
        assert handle.getframerate() == 48_000
        assert handle.getnframes() == 3
    assert recorder.items()[0].name == recording.name


def test_recorder_saves_iq_npy(tmp_path) -> None:
    recorder = Recorder(tmp_path)
    blocks = [np.ones(8, dtype=np.complex64), np.zeros(8, dtype=np.complex64)]

    recording = recorder.save_iq(blocks, 1090.0, 10)

    assert recording.kind == "iq"
    samples = np.load(Recorder(tmp_path).path(recording.name))
    assert len(samples) == 16
    assert samples.dtype == np.complex64
    assert "1090.000000" in recording.name


def test_recorder_rejects_path_traversal(tmp_path) -> None:
    assert Recorder(tmp_path).path("../secret") is None


def test_recorder_deletes_saved_file(tmp_path) -> None:
    recorder = Recorder(tmp_path)
    recording = recorder.save_audio(
        np.zeros(8, dtype=np.float32).tobytes(), 98.0, "FM", 30
    )

    assert recorder.delete(recording.name) is True
    assert recorder.items() == ()
    assert recorder.delete(recording.name) is False


def test_recorder_delete_rejects_path_traversal(tmp_path) -> None:
    assert Recorder(tmp_path).delete("../secret") is False
