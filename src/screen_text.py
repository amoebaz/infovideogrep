"""Texto que aparece en pantalla en un vídeo, leído con un modelo de visión.

Muchos vídeos cortos (sobre todo los de listas: "7 bandas si te gusta X") solo
escriben los nombres en pantalla, sin decirlos, así que la transcripción del
audio no los recoge. Se sacan fotogramas repartidos por todo el vídeo, se unen
en un único mosaico y se pide a un modelo de visión que transcriba el texto.
"""
import base64
import logging
import os
import subprocess

from openai import OpenAI

logger = logging.getLogger(__name__)

PROMPT = (
    "La imagen es un mosaico de fotogramas de un vídeo corto, en orden de lectura "
    "(de izquierda a derecha y de arriba abajo). Transcribe el texto superpuesto que "
    "aparece en pantalla (títulos, rótulos, nombres, subtítulos), en orden y sin repetir "
    "el mismo texto aunque salga en varios fotogramas. Ignora las marcas de agua "
    "(TikTok, @usuario) y la interfaz. Si no hay texto, responde solo: (sin texto)"
)
_NO_TEXT = {"", "(sin texto)", "sin texto"}
_COLUMNS, _ROWS = 6, 4


def _frame_interval(duration: float | None, max_frames: int, min_interval: int = 2) -> int:
    """Seconds between frames so that at most ``max_frames`` cover the video."""
    if not duration:
        return min_interval
    return max(min_interval, int(round(duration / max_frames)))


def _video_duration(video_path: str) -> float | None:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video_path],
        capture_output=True, text=True, timeout=60,
    )
    try:
        return float(result.stdout.strip())
    except ValueError:
        return None


def _make_mosaic(video_path: str, tmp_dir: str, max_frames: int) -> str:
    interval = _frame_interval(_video_duration(video_path), max_frames)
    mosaic = os.path.join(tmp_dir, f"{os.path.basename(video_path)}.mosaico.jpg")
    result = subprocess.run(
        [
            "ffmpeg", "-loglevel", "error", "-y", "-i", video_path,
            "-vf", f"fps=1/{interval},scale=320:-2,tile={_COLUMNS}x{_ROWS}",
            "-frames:v", "1", "-q:v", "5", mosaic,
        ],
        capture_output=True, text=True, timeout=180,
    )
    if result.returncode != 0 or not os.path.isfile(mosaic):
        raise RuntimeError(f"ffmpeg failed: {result.stderr[-300:]}")
    return mosaic


def extract_screen_text(
    video_path: str,
    tmp_dir: str,
    config: dict,
    providers: list[dict],
    timeout: float = 90,
) -> str:
    """Return the on-screen text of the video, or "" if there is none or it
    could not be read. Never raises: the audio transcription is enough to go on.

    ``config["models"]`` lists ``{provider, model}`` pairs tried in order; the
    provider's base_url and api_key come from ``providers`` (the ``llm`` ones)
    and a provider without api_key is skipped."""
    by_name = {p.get("name"): p for p in providers}
    mosaic = None
    try:
        mosaic = _make_mosaic(video_path, tmp_dir, config.get("max_frames", _COLUMNS * _ROWS))
        with open(mosaic, "rb") as f:
            image = base64.b64encode(f.read()).decode()
        for entry in config.get("models", []):
            provider = by_name.get(entry["provider"]) or {}
            if not provider.get("api_key"):
                continue
            client = OpenAI(
                base_url=provider["base_url"], api_key=provider["api_key"],
                timeout=timeout, max_retries=0,
            )
            try:
                response = client.chat.completions.create(
                    model=entry["model"],
                    temperature=0.1,
                    messages=[{"role": "user", "content": [
                        {"type": "text", "text": PROMPT},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image}"}},
                    ]}],
                )
                text = (response.choices[0].message.content or "").strip()
            except Exception as e:
                logger.warning(f"Screen text with {entry['provider']}:{entry['model']} failed: {e}")
                continue
            return "" if text.lower() in _NO_TEXT else text
        logger.warning("Screen text: no vision model answered")
    except Exception as e:
        logger.warning(f"Screen text skipped: {e}")
    finally:
        if mosaic and os.path.exists(mosaic):
            os.remove(mosaic)
    return ""
