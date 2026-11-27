# src/downloader.py
import json
import os
import re
import subprocess
import time
from src.telegram import download_telegram_file


class DurationExceeded(Exception):
    def __init__(self, duration: int, max_duration: int):
        self.duration = duration
        self.max_duration = max_duration
        super().__init__(f"Duration {duration}s exceeds max {max_duration}s")


class PhotoPost(Exception):
    """The URL is a TikTok photo post (images with background music), which
    has no video to transcribe. ``text`` describes it from its metadata."""

    def __init__(self, text: str):
        self.text = text
        super().__init__("TikTok photo post")


# yt-dlp no soporta los posts de fotos y lo dice con la URL ya resuelta.
_TIKTOK_PHOTO = re.compile(r"Unsupported URL: (https://www\.tiktok\.com/@[^/\s]+)/photo/(\d+)")
_ORIGINAL_SOUND = {"original sound", "originalton", "sonido original", "son original", "suono originale", "som original"}


def _tiktok_photo_post_text(profile_url: str, post_id: str) -> str:
    """Describe a TikTok photo post from its metadata. Asking for the same post
    as /video/ makes yt-dlp extract it: there is no video, but the music track,
    its artist and album, the account and the caption come through."""
    result = subprocess.run(
        ["yt-dlp", "--no-warnings", "--skip-download", "-J", f"{profile_url}/video/{post_id}"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode != 0:
        raise RuntimeError(f"yt-dlp failed on photo post: {result.stderr}")
    meta = json.loads(result.stdout)

    artists = ", ".join(meta.get("artists") or []) or meta.get("artist") or ""
    track = meta.get("track") or ""
    if not track or track.strip().lower() in _ORIGINAL_SOUND:
        music = f"sonido original de {artists}" if artists else ""
    else:
        music = f"«{track}»" + (f" de {artists}" if artists else "")
        if meta.get("album") and meta["album"] != track:
            music += f", del álbum «{meta['album']}»"

    account = meta.get("channel") or meta.get("uploader") or ""
    if meta.get("uploader") and meta["uploader"] != account:
        account += f" (@{meta['uploader']})"
    lines = ["Post de fotos de TikTok: imágenes con música de fondo, sin vídeo ni voz."]
    if account:
        lines.append(f"Cuenta que lo publica: {account}")
    if music:
        lines.append(f"Música del post: {music}")
    if meta.get("description"):
        lines.append(f"Texto del post: {meta['description'].strip()}")
    return "\n".join(lines)


def _ytdlp_probe_duration(url: str) -> int | None:
    """Return video duration in seconds, or None if it can't be determined."""
    result = subprocess.run(
        ["yt-dlp", "--no-warnings", "--skip-download", "--print", "%(duration)s", url],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != 0:
        return None
    out = result.stdout.strip().splitlines()
    if not out:
        return None
    try:
        return int(float(out[-1]))
    except ValueError:
        return None


def _download_with_ytdlp(url: str, dest_dir: str, attempts: int = 3) -> str:
    output_template = os.path.join(dest_dir, "%(id)s.%(ext)s")
    # TikTok desafía a las IPs de datacenter de forma intermitente ("Unexpected
    # response from webpage request" / "challenge cookie"); reintentar con pausa
    # suele bastar. Si falla, el bot avanza el offset igualmente y el vídeo se
    # pierde, así que merece la pena insistir antes de rendirse.
    for attempt in range(1, attempts + 1):
        result = subprocess.run(
            [
                "yt-dlp",
                "--no-playlist",
                # TikTok anuncia audio AAC en los formatos bytevc1/h265 pero sirve
                # ficheros sin stream de audio; los h264 sí lo traen de verdad.
                "-S", "vcodec:h264",
                "-o", output_template,
                "--print", "after_move:filepath",
                url,
            ],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if result.returncode == 0:
            break
        photo = _TIKTOK_PHOTO.search(result.stderr)
        if photo:
            raise PhotoPost(_tiktok_photo_post_text(photo.group(1), photo.group(2)))
        if attempt < attempts:
            time.sleep(20)
    if result.returncode != 0:
        raise RuntimeError(f"yt-dlp failed: {result.stderr}")

    filepath = result.stdout.strip().splitlines()[-1]
    if not os.path.isfile(filepath):
        raise FileNotFoundError(f"yt-dlp output not found: {filepath}")
    return filepath


def download_video(
    parsed: dict,
    dest_dir: str,
    bot_token: str,
    max_duration_seconds: int | None = None,
) -> str:
    if parsed["type"] == "url":
        if max_duration_seconds:
            duration = _ytdlp_probe_duration(parsed["url"])
            if duration is not None and duration > max_duration_seconds:
                raise DurationExceeded(duration, max_duration_seconds)
        return _download_with_ytdlp(parsed["url"], dest_dir)
    elif parsed["type"] == "video":
        duration = parsed.get("duration")
        if max_duration_seconds and duration and duration > max_duration_seconds:
            raise DurationExceeded(duration, max_duration_seconds)
        file_id = parsed["file_id"]
        dest_path = os.path.join(dest_dir, f"{file_id}.mp4")
        return download_telegram_file(bot_token, file_id, dest_path)
    else:
        raise ValueError(f"Unknown parsed type: {parsed['type']}")
