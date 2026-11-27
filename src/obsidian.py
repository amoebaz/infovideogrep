import os
import re
from datetime import datetime

DEFAULT_ICON = "📌"

PENDING_DIR = "Pendientes"
PROCESSED_DIR = "Procesadas"

_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_PENDING_STATES = ("pendiente", "error_llm", "error_descarga")
_DATE_HEADER = re.compile(r"(?m)^## (\d{4}-\d{2}-\d{2})[ \t]*$")


def _write_file(path: str, content: str) -> None:
    """Write ``content`` to ``path`` through a temp file + rename.

    In production Syncthing runs as another user and leaves the files it
    syncs as 644 with the ACL mask at r--, so the bot cannot open them for
    writing. Replacing the file only needs write access to the directory,
    which the bot has. The temp file uses Syncthing's own temp-name pattern
    so it never gets synced half-written."""
    directory = os.path.dirname(path) or "."
    tmp = os.path.join(directory, f".syncthing.{os.path.basename(path)}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(content)
        os.chmod(tmp, 0o664)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def _sanitize_filename(text: str) -> str:
    cleaned = _INVALID_FILENAME_CHARS.sub("", text).strip()
    return cleaned or "video"


def _unique_path(directory: str, filename: str) -> str:
    base, ext = os.path.splitext(filename)
    path = os.path.join(directory, filename)
    counter = 2
    while os.path.exists(path):
        path = os.path.join(directory, f"{base} ({counter}){ext}")
        counter += 1
    return path


def save_transcription(
    vault_dir: str,
    *,
    url: str,
    text: str,
    dt: datetime,
    slug: str,
    estado: str = "pendiente",
    intentos: int = 0,
) -> str:
    subdir = PENDING_DIR if estado in _PENDING_STATES else PROCESSED_DIR
    directory = os.path.join(vault_dir, subdir)
    os.makedirs(directory, exist_ok=True)
    filename = f"{dt:%Y-%m-%d %H-%M} - {_sanitize_filename(slug)}.md"
    path = _unique_path(directory, filename)

    content = (
        "---\n"
        f"fecha: {dt.isoformat(timespec='seconds')}\n"
        f"url: {url}\n"
        f"estado: {estado}\n"
        f"intentos: {intentos}\n"
        "---\n\n"
        "# Transcripción\n\n"
        f"{text.strip()}\n"
    )
    _write_file(path, content)
    return path


def update_estado(path: str, estado: str, intentos: int | None = None) -> None:
    with open(path, "r", encoding="utf-8") as f:
        content = f.read()
    frontmatter_end = content.index("\n---") + 1
    frontmatter = content[:frontmatter_end]
    frontmatter = re.sub(r"(?m)^estado: .*$", f"estado: {estado}", frontmatter, count=1)
    if intentos is not None:
        frontmatter = re.sub(r"(?m)^intentos: .*$", f"intentos: {intentos}", frontmatter, count=1)
    _write_file(path, frontmatter + content[frontmatter_end:])


def mark_processed(path: str, vault_dir: str) -> str:
    update_estado(path, "procesada")
    processed_dir = os.path.join(vault_dir, PROCESSED_DIR)
    os.makedirs(processed_dir, exist_ok=True)
    dest = _unique_path(processed_dir, os.path.basename(path))
    os.replace(path, dest)
    return dest


def format_entry(
    items: list[dict],
    url: str,
    date_str: str,
    category_icons: dict[str, str],
    failed: bool = False,
) -> str:
    if failed or not items:
        return f"- ⚠️ **No se pudo transcribir**\n  [enlace al video]({url})\n"

    lines = []
    for item in items:
        icon = category_icons.get(item["category"], DEFAULT_ICON)
        lines.append(
            f"- {icon} **{item['category']}**: {item['name']} — \"{item['description']}\"\n"
            f"  [enlace al video]({url})"
        )
    return "\n".join(lines) + "\n"


def route_items(
    items: list[dict],
    summary_files: list[dict],
    default_file: str,
) -> dict[str, list[dict]]:
    category_to_file = {
        category: entry["file"]
        for entry in summary_files
        for category in entry["categories"]
    }
    routed: dict[str, list[dict]] = {}
    for item in items:
        filename = category_to_file.get(item.get("category"), default_file)
        routed.setdefault(filename, []).append(item)
    return routed


def append_to_markdown(path: str, entry: str, date_str: str) -> None:
    """Insert ``entry`` in the summary file keeping newest-first order: date
    sections are sorted descending and, within a section, the newest entry
    goes on top."""
    header = f"## {date_str}"
    entry = entry.strip("\n") + "\n"

    content = ""
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()

    headers = list(_DATE_HEADER.finditer(content))
    same_day = next((m for m in headers if m.group(1) == date_str), None)
    if same_day is not None:
        # Nueva entrada al principio de su sección, pegada a la cabecera.
        rest = content[same_day.end():].lstrip("\n")
        content = content[:same_day.end()] + "\n\n" + entry + rest
    else:
        section = header + "\n\n" + entry
        older = next((m for m in headers if m.group(1) < date_str), None)
        if older is not None:
            before = content[:older.start()].rstrip("\n")
            before = before + "\n\n" if before else ""
            content = before + section + "\n" + content[older.start():]
        else:
            before = content.rstrip("\n")
            content = (before + "\n\n" if before else "") + section

    content = content.rstrip("\n") + "\n"

    dirname = os.path.dirname(path)
    if dirname:
        os.makedirs(dirname, exist_ok=True)
    _write_file(path, content)
