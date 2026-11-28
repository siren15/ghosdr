"""NiceGUI element that plays the server's PCM stream in the browser."""

from pathlib import Path

from nicegui import dependencies, ui

from ghosdr.audio import AUDIO_RATE


class BrowserAudio(ui.element):
    """Hidden element owning the browser-side WebAudio player."""

    _js_path = Path(__file__).parent / 'browser_audio.js'
    component = dependencies.register_vue_component(
        _js_path, max_time=_js_path.stat().st_mtime
    )

    def __init__(self) -> None:
        super().__init__()
        self._props['enabled'] = False
        self._props['sampleRate'] = AUDIO_RATE
        self._props['endpoint'] = '/audio.pcm'
