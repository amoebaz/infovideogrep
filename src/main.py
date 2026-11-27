import argparse
import glob
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime

from src.config import load_config
from src.telegram import parse_message, get_updates, read_offset, write_offset
from src.downloader import download_video, DurationExceeded, PhotoPost
from src.screen_text import extract_screen_text
from src.transcriber import transcribe
from src.extractor import extract_data
from src.obsidian import (
    format_entry,
    append_to_markdown,
    save_transcription,
    update_estado,
    mark_processed,
    route_items,
    PENDING_DIR,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)


def _ensure_ollama_running(model: str) -> None:
    """Start ollama serve if not already running, then pull the model if needed."""
    try:
        import httpx
        httpx.get("http://localhost:11434/api/tags", timeout=3.0)
        logger.info("Ollama already running")
    except Exception:
        if not shutil.which("ollama"):
            raise RuntimeError("ollama is not installed")
        logger.info("Starting ollama serve...")
        subprocess.Popen(
            ["ollama", "serve"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(15):
            time.sleep(1)
            try:
                import httpx
                httpx.get("http://localhost:11434/api/tags", timeout=2.0)
                break
            except Exception:
                continue
        else:
            raise RuntimeError("ollama failed to start within 15 seconds")
        logger.info("Ollama started")

    result = subprocess.run(
        ["ollama", "list"],
        capture_output=True, text=True, timeout=10,
    )
    model_base = model.split(":")[0] if ":" in model else model
    if model_base not in result.stdout:
        logger.info(f"Pulling ollama model {model}...")
        subprocess.run(
            ["ollama", "pull", model],
            timeout=600,
        )


def _primary_model_configs(llm_config: dict) -> list[dict]:
    """Expand the ``llm`` section into one client config per model, in order.

    With ``providers`` (each with its own base_url, api_key and models) a
    provider without api_key is skipped, so a key can be added later without
    touching config.yaml. Without it, the old single-provider form
    (base_url + api_key + models/model) still works."""
    timeout = {"timeout": llm_config["timeout"]} if "timeout" in llm_config else {}
    if "providers" in llm_config:
        configs = []
        for provider in llm_config["providers"]:
            if not provider.get("api_key"):
                continue
            for model in provider.get("models", []):
                configs.append({
                    "provider": provider.get("name", ""),
                    "base_url": provider["base_url"],
                    "api_key": provider["api_key"],
                    "model": model,
                    **timeout,
                })
        return configs
    models = llm_config.get("models") or (
        [llm_config["model"]] if llm_config.get("model") else []
    )
    return [{**llm_config, "model": model} for model in models]


def _extract_with_fallback(
    text: str,
    llm_config: dict,
    category_names: list[str],
    llm_fallback_config: dict | None,
) -> list[dict] | None:
    """Try each primary model in order (free tiers rotate between 429/503/ok),
    with a retry per model, then fall back to the secondary LLM if configured."""
    for model_config in _primary_model_configs(llm_config):
        model = f"{model_config.get('provider', '')}:{model_config['model']}".lstrip(":")
        for attempt in range(2):
            try:
                return extract_data(text, model_config, category_names)
            except Exception as e:
                logger.warning(f"Primary LLM {model} attempt {attempt + 1} failed: {e}")

    if llm_fallback_config:
        logger.info("Switching to fallback LLM (Ollama)...")
        try:
            _ensure_ollama_running(llm_fallback_config["model"])
            return extract_data(text, llm_fallback_config, category_names)
        except Exception as e:
            logger.warning(f"Fallback LLM failed: {e}")

    return None


def _source_slug(parsed: dict) -> str:
    """Short platform name for the transcription filename."""
    url = parsed.get("url", "")
    if "tiktok" in url:
        return "tiktok"
    if "youtube" in url or "youtu.be" in url:
        return "youtube"
    if "instagram" in url:
        return "instagram"
    return "telegram"


def process_message(
    parsed: dict,
    bot_token: str,
    whisper_model: str,
    llm_config: dict,
    markdown_config: dict,
    tmp_dir: str,
    categories: list[dict],
    llm_fallback_config: dict | None = None,
    max_duration_seconds: int | None = None,
    whisper_device: str = "cpu",
    whisper_compute_type: str = "int8",
    intentos: int = 0,
    received_at: datetime | None = None,
    screen_text_config: dict | None = None,
) -> str:
    """Run the full pipeline for one message and return the final ``estado``
    of its note (procesada, error_llm, error_descarga, duracion_excedida,
    transcripcion_vacia). ``intentos`` is the number of previous failed
    download attempts (used by --retry-failed). ``received_at`` keeps the date
    the video was first received when it is reprocessed."""
    now = received_at or datetime.now()
    today = now.date().isoformat()
    url = parsed.get("url", "video reenviado sin enlace")
    slug = _source_slug(parsed)

    vault_dir = markdown_config["vault_inbox_dir"]
    summary_files = markdown_config["summary_files"]
    default_file = markdown_config["default_summary_file"]

    category_names = [c["name"] for c in categories]
    category_icons = {c["name"]: c["icon"] for c in categories}

    photo_text = None
    try:
        video_path = download_video(
            parsed, tmp_dir, bot_token, max_duration_seconds=max_duration_seconds
        )
    except PhotoPost as e:
        # Post de fotos: no hay nada que transcribir; sus metadatos (canción,
        # artista, pie) hacen de transcripción.
        photo_text = e.text
    except DurationExceeded as e:
        save_transcription(
            vault_dir, url=url, dt=now, slug=slug, estado="duracion_excedida",
            text=(
                f"Duración excedida: {e.duration // 60} min "
                f"(máximo {e.max_duration // 60} min). Sin transcripción.\n\n"
                f"[enlace al video]({url})"
            ),
        )
        logger.warning(f"Skipped video ({e.duration}s > {e.max_duration}s)")
        return "duracion_excedida"
    except Exception as e:
        # No perder nunca el vídeo: TikTok bloquea la IP del servidor a rachas
        # y el offset de Telegram avanza igualmente. Dejamos la URL en
        # Pendientes/ para reprocesarla más tarde con --retry-failed.
        error = str(e).strip()
        error_line = next(
            (line for line in reversed(error.splitlines()) if "ERROR" in line), error
        )
        save_transcription(
            vault_dir, url=url, dt=now, slug=slug, estado="error_descarga",
            intentos=intentos + 1,
            text=(
                f"Descarga fallida: {error_line[:500]}\n\n"
                f"[enlace al video]({url})"
            ),
        )
        logger.error(f"Download failed, URL saved in Pendientes: {error_line[:200]}")
        return "error_descarga"
    if photo_text is not None:
        text = photo_text
        logger.info(f"TikTok photo post, using its metadata: {text[:100]}...")
    else:
        logger.info(f"Downloaded: {video_path}")
        text = transcribe(
            video_path,
            model_size=whisper_model,
            device=whisper_device,
            compute_type=whisper_compute_type,
        )
        logger.info(f"Transcription ({len(text)} chars): {text[:100]}...")

        if screen_text_config:
            # Lo que solo aparece escrito en pantalla (típico de los vídeos-lista).
            screen = extract_screen_text(
                video_path, tmp_dir, screen_text_config,
                llm_config.get("providers", []), timeout=llm_config.get("timeout", 90),
            )
            if screen:
                logger.info(f"Screen text ({len(screen)} chars): {screen[:100]}...")
                text = (text.strip() + "\n\n## Texto en pantalla\n\n" + screen).strip()

        if os.path.exists(video_path):
            os.remove(video_path)

    if not text.strip():
        save_transcription(
            vault_dir, url=url, dt=now, slug=slug, estado="transcripcion_vacia",
            text=f"Whisper no produjo texto.\n\n[enlace al video]({url})",
        )
        logger.warning("Empty transcription, archived with state")
        return "transcripcion_vacia"

    pending_path = save_transcription(vault_dir, url=url, dt=now, slug=slug, text=text)
    logger.info(f"Transcription saved: {pending_path}")

    items = _extract_with_fallback(text, llm_config, category_names, llm_fallback_config)

    if items is None:
        update_estado(pending_path, "error_llm", intentos=1)
        logger.error("LLM extraction failed, transcription left pending")
        return "error_llm"

    for filename, file_items in route_items(items, summary_files, default_file).items():
        entry = format_entry(file_items, url, date_str=today, category_icons=category_icons)
        append_to_markdown(os.path.join(vault_dir, filename), entry, date_str=today)
    mark_processed(pending_path, vault_dir)
    logger.info(f"Added {len(items)} items across summary files")
    return "procesada"


def _process_kwargs(config: dict) -> dict:
    """Shared process_message kwargs derived from the config (all but parsed/tmp_dir)."""
    return {
        "bot_token": config["telegram"]["bot_token"],
        "whisper_model": config["whisper"]["model"],
        "whisper_device": config["whisper"].get("device", "cpu"),
        "whisper_compute_type": config["whisper"].get("compute_type", "int8"),
        "llm_config": config["llm"],
        "llm_fallback_config": config.get("llm_fallback"),
        "markdown_config": config["markdown"],
        "categories": config.get("categories", []),
        "max_duration_seconds": config.get("processing", {}).get("max_duration_seconds"),
        "screen_text_config": config.get("screen_text"),
    }


def poll_once(config: dict) -> int:
    """Poll Telegram for pending messages and process them. Returns count of processed messages."""
    bot_token = config["telegram"]["bot_token"]
    offset_file = config["telegram"]["offset_file"]
    kwargs = _process_kwargs(config)

    offset = read_offset(offset_file)
    updates = get_updates(bot_token, offset)

    if not updates:
        return 0

    logger.info(f"Processing {len(updates)} updates")
    processed = 0

    with tempfile.TemporaryDirectory() as tmp_dir:
        for update in updates:
            message = update.get("message", {})
            parsed = parse_message(message)

            if parsed is None:
                logger.debug(f"Skipping irrelevant message {message.get('message_id')}")
            else:
                try:
                    process_message(parsed=parsed, tmp_dir=tmp_dir, **kwargs)
                    processed += 1
                except Exception as e:
                    logger.error(f"Failed to process message: {e}")

            new_offset = update["update_id"] + 1
            write_offset(offset_file, new_offset)

    return processed


def process_urls(config: dict, urls_file: str) -> int:
    """Process a file with one video URL per line (blank lines and # comments
    ignored) through the full pipeline. Returns count of processed URLs."""
    kwargs = _process_kwargs(config)

    with open(urls_file, "r", encoding="utf-8") as f:
        urls = [line.strip() for line in f if line.strip() and not line.strip().startswith("#")]

    logger.info(f"Processing {len(urls)} URLs from {urls_file}")
    processed = 0

    with tempfile.TemporaryDirectory() as tmp_dir:
        for url in urls:
            try:
                status = process_message(
                    parsed={"type": "url", "url": url}, tmp_dir=tmp_dir, **kwargs
                )
                if status != "error_descarga":
                    processed += 1
            except Exception as e:
                logger.error(f"Failed to process {url}: {e}")

    return processed


_FRONTMATTER_FIELD = re.compile(r"(?m)^(fecha|url|estado|intentos): (.*)$")


def _read_frontmatter(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        head = f.read(4096)
    end = head.find("\n---", 3)
    return dict(_FRONTMATTER_FIELD.findall(head[: end if end != -1 else len(head)]))


def _parse_fecha(frontmatter: dict) -> datetime | None:
    """Fecha original de una nota (``fecha: 2026-09-10T15:40:17``), o None."""
    try:
        return datetime.fromisoformat(frontmatter.get("fecha", ""))
    except ValueError:
        return None


def retry_failed_downloads(config: dict) -> int:
    """Re-run the pipeline for every ``error_descarga`` note in Pendientes/
    (videos whose download failed, typically TikTok blocking the server IP).
    Meant to be run from a network TikTok does not block. Returns the count
    of videos that made it past the download step."""
    kwargs = _process_kwargs(config)
    pending_dir = os.path.join(config["markdown"]["vault_inbox_dir"], PENDING_DIR)
    notes = []
    for path in sorted(glob.glob(os.path.join(pending_dir, "*.md"))):
        fm = _read_frontmatter(path)
        if fm.get("estado") == "error_descarga" and fm.get("url", "").startswith("http"):
            notes.append((path, fm["url"], int(fm.get("intentos") or 0), _parse_fecha(fm)))

    if not notes:
        logger.info("No failed downloads to retry")
        return 0

    logger.info(f"Retrying {len(notes)} failed downloads")
    recovered = 0
    with tempfile.TemporaryDirectory() as tmp_dir:
        for path, url, intentos, received_at in notes:
            # La nota vieja se sustituye por la que genere este intento (nueva
            # transcripción o nueva nota de fallo con intentos+1).
            os.remove(path)
            try:
                status = process_message(
                    parsed={"type": "url", "url": url}, tmp_dir=tmp_dir,
                    intentos=intentos, received_at=received_at, **kwargs,
                )
            except Exception as e:
                logger.error(f"Failed to reprocess {url}: {e}")
                save_transcription(
                    config["markdown"]["vault_inbox_dir"], url=url, dt=received_at or datetime.now(),
                    slug=_source_slug({"url": url}), estado="error_descarga",
                    intentos=intentos + 1,
                    text=f"Reproceso fallido: {str(e)[:500]}\n\n[enlace al video]({url})",
                )
                continue
            if status != "error_descarga":
                recovered += 1
    return recovered


def run_watch(config: dict, interval: int) -> None:
    logger.info(f"Watch mode: polling every {interval}s (Ctrl+C to stop)")
    try:
        while True:
            try:
                count = poll_once(config)
            except Exception as e:
                # Cortes de red/DNS del servidor: no tumbar el proceso, reintentar.
                logger.error(f"Poll failed: {e}")
                count = None
            if count is None:
                logger.info(f"Retrying in {interval}s...")
            elif count == 0:
                logger.info(f"No new messages, waiting {interval}s...")
            else:
                logger.info(f"Processed {count} messages, waiting {interval}s...")
            time.sleep(interval)
    except KeyboardInterrupt:
        logger.info("Watch mode stopped")


def main():
    parser = argparse.ArgumentParser(description="InfoVideoGrep — extract info from short/long videos")
    parser.add_argument(
        "--watch", "-w",
        type=int,
        nargs="?",
        const=60,
        default=None,
        metavar="SECONDS",
        help="Run in loop, polling every N seconds (default: 60)",
    )
    parser.add_argument(
        "--urls",
        type=str,
        default=None,
        metavar="FILE",
        help="Process video URLs from a file (one per line) instead of polling Telegram",
    )
    parser.add_argument(
        "--retry-failed",
        action="store_true",
        help="Reprocess the error_descarga notes in Pendientes/ (videos whose download failed)",
    )
    args = parser.parse_args()

    config_path = os.environ.get("INFOVIDEOGREP_CONFIG", "config.yaml")
    config = load_config(config_path)

    if args.urls is not None:
        count = process_urls(config, args.urls)
        logger.info(f"Done, processed {count} URLs")
        return

    if args.retry_failed:
        count = retry_failed_downloads(config)
        logger.info(f"Done, recovered {count} videos")
        return

    if args.watch is not None:
        run_watch(config, args.watch)
    else:
        count = poll_once(config)
        if count == 0:
            logger.info("No new messages")
        else:
            logger.info(f"Done, processed {count} messages")


if __name__ == "__main__":
    main()
