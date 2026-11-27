import os
import tempfile
from unittest.mock import MagicMock, patch

from src.screen_text import extract_screen_text, _frame_interval

PROVIDERS = [
    {"name": "nvidia", "base_url": "https://nim/v1", "api_key": "n", "models": []},
    {"name": "openrouter", "base_url": "https://or/v1", "api_key": "o", "models": []},
    {"name": "sinclave", "base_url": "https://x/v1", "api_key": "", "models": []},
]
CONFIG = {
    "models": [
        {"provider": "sinclave", "model": "x/vl"},
        {"provider": "nvidia", "model": "nvidia/vl"},
        {"provider": "openrouter", "model": "nvidia/vl:free"},
    ],
    "max_frames": 24,
}


def _mosaic(tmpdir):
    """Simula ffmpeg: crea el mosaico que pide el comando."""
    def run(cmd, **kwargs):
        if cmd[0] == "ffprobe":
            return MagicMock(returncode=0, stdout="48.3\n", stderr="")
        with open(cmd[-1], "wb") as f:
            f.write(b"\xff\xd8jpeg")
        return MagicMock(returncode=0, stdout="", stderr="")
    return run


def _client(answers):
    """Cliente OpenAI falso: cada llamada consume la siguiente respuesta (o excepción)."""
    calls = []

    def factory(base_url, api_key, **kwargs):
        client = MagicMock()

        def create(**kw):
            calls.append((base_url, kw["model"]))
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            choice = MagicMock()
            choice.message.content = answer
            return MagicMock(choices=[choice])

        client.chat.completions.create.side_effect = create
        return client

    return factory, calls


def test_frame_interval_spreads_frames_over_long_videos():
    assert _frame_interval(48, max_frames=24) == 2      # vídeo corto: cada 2 s
    assert _frame_interval(3600, max_frames=24) == 150  # una hora: 24 fotogramas
    assert _frame_interval(None, max_frames=24) == 2


def test_extract_screen_text_skips_provider_without_key_and_falls_back():
    with tempfile.TemporaryDirectory() as tmpdir:
        factory, calls = _client([Exception("503"), "PENDULUM\nTHE QEMISTS"])
        with (
            patch("src.screen_text.subprocess.run", side_effect=_mosaic(tmpdir)),
            patch("src.screen_text.OpenAI", side_effect=factory),
        ):
            text = extract_screen_text("/v.mp4", tmpdir, CONFIG, PROVIDERS)

    assert text == "PENDULUM\nTHE QEMISTS"
    assert calls == [("https://nim/v1", "nvidia/vl"), ("https://or/v1", "nvidia/vl:free")]


def test_extract_screen_text_no_text_answer_is_empty():
    with tempfile.TemporaryDirectory() as tmpdir:
        factory, _ = _client(["(sin texto)"])
        with (
            patch("src.screen_text.subprocess.run", side_effect=_mosaic(tmpdir)),
            patch("src.screen_text.OpenAI", side_effect=factory),
        ):
            assert extract_screen_text("/v.mp4", tmpdir, CONFIG, PROVIDERS) == ""


def test_extract_screen_text_never_raises():
    """Si ffmpeg o todos los modelos fallan, se sigue solo con el audio."""
    with tempfile.TemporaryDirectory() as tmpdir:
        with patch("src.screen_text.subprocess.run", side_effect=FileNotFoundError("ffmpeg")):
            assert extract_screen_text("/v.mp4", tmpdir, CONFIG, PROVIDERS) == ""

        factory, _ = _client([Exception("a"), Exception("b")])
        with (
            patch("src.screen_text.subprocess.run", side_effect=_mosaic(tmpdir)),
            patch("src.screen_text.OpenAI", side_effect=factory),
        ):
            assert extract_screen_text("/v.mp4", tmpdir, CONFIG, PROVIDERS) == ""
        assert not [f for f in os.listdir(tmpdir) if f.endswith(".jpg")]
