import os
import tempfile
from datetime import datetime

from src.obsidian import (
    format_entry,
    append_to_markdown,
    route_items,
    save_transcription,
    update_estado,
    mark_processed,
    PENDING_DIR,
    PROCESSED_DIR,
)


CATEGORY_ICONS = {
    "Software": "🖥️",
    "Serie": "📺",
    "Película": "🎬",
    "Música": "🎵",
}


def test_format_entry_software():
    items = [{"category": "Software", "name": "Cursor", "description": "Editor de código con IA"}]
    url = "https://www.tiktok.com/@user/video/123"
    result = format_entry(items, url, date_str="2026-03-23", category_icons=CATEGORY_ICONS)
    assert "🖥️" in result
    assert "**Software**" in result
    assert "Cursor" in result
    assert url in result


def test_format_entry_multiple_items():
    items = [
        {"category": "Software", "name": "Cursor", "description": "Editor con IA"},
        {"category": "Serie", "name": "Severance", "description": "Thriller en Apple TV+"},
    ]
    result = format_entry(items, "https://tiktok.com/v/1", date_str="2026-03-23", category_icons=CATEGORY_ICONS)
    assert "🖥️" in result
    assert "📺" in result
    assert "Cursor" in result
    assert "Severance" in result


def test_format_entry_unknown_category_uses_default_icon():
    items = [{"category": "Receta", "name": "Tortilla", "description": "Patata"}]
    result = format_entry(items, "https://tiktok.com/v/1", date_str="2026-03-23", category_icons=CATEGORY_ICONS)
    assert "📌" in result
    assert "**Receta**" in result


def test_format_entry_no_transcription():
    result = format_entry([], "https://tiktok.com/v/1", date_str="2026-03-23", category_icons=CATEGORY_ICONS, failed=True)
    assert "no se pudo transcribir" in result.lower()


def test_append_to_markdown_creates_file():
    with tempfile.TemporaryDirectory() as tmpdir:
        path = os.path.join(tmpdir, "VideoInbox.md")
        entry = "- 🖥️ **Software**: Cursor — \"Editor con IA\"\n  [enlace](https://tiktok.com/v/1)\n"
        append_to_markdown(path, entry, date_str="2026-03-23")

        with open(path, "r") as f:
            content = f.read()
        assert "## 2026-03-23" in content
        assert "Cursor" in content


def test_append_to_markdown_groups_same_date():
    with tempfile.TemporaryDirectory() as tmpdir:
        path = os.path.join(tmpdir, "VideoInbox.md")
        entry1 = "- 🖥️ **Software**: Cursor — \"Editor con IA\"\n  [enlace](https://tiktok.com/v/1)\n"
        entry2 = "- 📺 **Serie**: Severance — \"Thriller\"\n  [enlace](https://tiktok.com/v/2)\n"
        append_to_markdown(path, entry1, date_str="2026-03-23")
        append_to_markdown(path, entry2, date_str="2026-03-23")

        with open(path, "r") as f:
            content = f.read()
        assert content.count("## 2026-03-23") == 1
        assert "Cursor" in content
        assert "Severance" in content


SUMMARY_FILES = [
    {"file": "Series y Películas.md", "categories": ["Serie", "Película"]},
    {"file": "Software.md", "categories": ["Software"]},
    {"file": "IA.md", "categories": ["IA"]},
]


def test_route_items_maps_categories_to_files():
    items = [
        {"category": "Serie", "name": "Severance", "description": "d"},
        {"category": "Película", "name": "Dune", "description": "d"},
        {"category": "Software", "name": "Cursor", "description": "d"},
    ]
    routed = route_items(items, SUMMARY_FILES, default_file="Otros.md")
    assert [i["name"] for i in routed["Series y Películas.md"]] == ["Severance", "Dune"]
    assert [i["name"] for i in routed["Software.md"]] == ["Cursor"]
    assert "Otros.md" not in routed


def test_route_items_unmapped_category_goes_to_default():
    items = [{"category": "Receta", "name": "Tortilla", "description": "d"}]
    routed = route_items(items, SUMMARY_FILES, default_file="Otros.md")
    assert [i["name"] for i in routed["Otros.md"]] == ["Tortilla"]


def test_route_items_empty():
    assert route_items([], SUMMARY_FILES, default_file="Otros.md") == {}


DT = datetime(2026, 7, 13, 18, 42)


def test_save_transcription_creates_pending_file():
    with tempfile.TemporaryDirectory() as vault:
        path = save_transcription(
            vault, url="https://youtu.be/abc", text="Texto completo del vídeo",
            dt=DT, slug="youtube",
        )
        assert os.path.dirname(path) == os.path.join(vault, PENDING_DIR)
        assert os.path.basename(path) == "2026-07-13 18-42 - youtube.md"
        with open(path) as f:
            content = f.read()
        assert "estado: pendiente" in content
        assert "intentos: 0" in content
        assert "url: https://youtu.be/abc" in content
        assert "fecha: 2026-07-13T18:42:00" in content
        assert "Texto completo del vídeo" in content


def test_save_transcription_terminal_state_goes_to_processed():
    with tempfile.TemporaryDirectory() as vault:
        path = save_transcription(
            vault, url="https://youtu.be/abc", text="Duración excedida.",
            dt=DT, slug="youtube", estado="duracion_excedida",
        )
        assert os.path.dirname(path) == os.path.join(vault, PROCESSED_DIR)
        with open(path) as f:
            assert "estado: duracion_excedida" in f.read()


def test_save_transcription_collision_adds_suffix():
    with tempfile.TemporaryDirectory() as vault:
        first = save_transcription(vault, url="u1", text="a", dt=DT, slug="tiktok")
        second = save_transcription(vault, url="u2", text="b", dt=DT, slug="tiktok")
        assert first != second
        assert os.path.basename(second) == "2026-07-13 18-42 - tiktok (2).md"


def test_save_transcription_sanitizes_slug_for_windows():
    with tempfile.TemporaryDirectory() as vault:
        path = save_transcription(vault, url="u", text="a", dt=DT, slug='vi:de*o?"raro"')
        for char in ':*?"':
            assert char not in os.path.basename(path)


def test_update_estado_rewrites_frontmatter_only():
    with tempfile.TemporaryDirectory() as vault:
        path = save_transcription(vault, url="u", text="estado: falso en el cuerpo no se toca", dt=DT, slug="x")
        update_estado(path, "error_llm", intentos=1)
        with open(path) as f:
            content = f.read()
        assert "estado: error_llm" in content
        assert "intentos: 1" in content
        assert "estado: falso en el cuerpo no se toca" in content


def test_update_estado_url_with_triple_dash_does_not_corrupt():
    with tempfile.TemporaryDirectory() as vault:
        path = save_transcription(
            vault, url="https://example.com/v?id=a---b", text="cuerpo", dt=DT, slug="x"
        )
        update_estado(path, "error_llm", intentos=1)
        with open(path) as f:
            content = f.read()
        assert "estado: error_llm" in content
        assert "intentos: 1" in content
        assert "url: https://example.com/v?id=a---b" in content
        assert "cuerpo" in content


def test_mark_processed_moves_to_processed_dir():
    with tempfile.TemporaryDirectory() as vault:
        path = save_transcription(vault, url="u", text="hola", dt=DT, slug="youtube")
        new_path = mark_processed(path, vault)
        assert not os.path.exists(path)
        assert os.path.dirname(new_path) == os.path.join(vault, PROCESSED_DIR)
        with open(new_path) as f:
            content = f.read()
        assert "estado: procesada" in content
        assert "hola" in content


def _read(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def test_append_to_markdown_new_date_goes_first():
    """Los ficheros de resumen van en orden inverso: la fecha más reciente arriba."""
    with tempfile.TemporaryDirectory() as tmpdir:
        path = os.path.join(tmpdir, "Software.md")
        old = "- 🖥️ **Software**: Cursor — \"Editor con IA\"\n  [enlace](https://tiktok.com/v/1)\n"
        new = "- 🖥️ **Software**: Zed — \"Editor rápido\"\n  [enlace](https://tiktok.com/v/2)\n"
        append_to_markdown(path, old, date_str="2026-03-23")
        append_to_markdown(path, new, date_str="2026-03-24")

        content = _read(path)
        assert content.index("## 2026-03-24") < content.index("## 2026-03-23")
        assert content == (
            "## 2026-03-24\n\n" + new + "\n"
            "## 2026-03-23\n\n" + old
        )


def test_append_to_markdown_same_date_new_entry_goes_first():
    with tempfile.TemporaryDirectory() as tmpdir:
        path = os.path.join(tmpdir, "Software.md")
        first = "- 🖥️ **Software**: Cursor — \"Editor con IA\"\n  [enlace](https://tiktok.com/v/1)\n"
        second = "- 📺 **Serie**: Severance — \"Thriller\"\n  [enlace](https://tiktok.com/v/2)\n"
        append_to_markdown(path, first, date_str="2026-03-23")
        append_to_markdown(path, second, date_str="2026-03-23")

        content = _read(path)
        assert content.count("## 2026-03-23") == 1
        assert content.index("Severance") < content.index("Cursor")
        assert content == "## 2026-03-23\n\n" + second + first


def test_append_to_markdown_older_date_inserted_in_descending_position():
    """Una fecha antigua (p.ej. reproceso de una transcripción vieja) se coloca
    entre las secciones que le corresponden, no arriba del todo."""
    with tempfile.TemporaryDirectory() as tmpdir:
        path = os.path.join(tmpdir, "Software.md")
        e = lambda n: f"- 🖥️ **Software**: {n} — \"d\"\n  [enlace](https://tiktok.com/v/{n})\n"
        append_to_markdown(path, e("a"), date_str="2026-03-20")
        append_to_markdown(path, e("c"), date_str="2026-03-24")
        append_to_markdown(path, e("b"), date_str="2026-03-22")
        append_to_markdown(path, e("z"), date_str="2026-03-01")

        content = _read(path)
        headers = [line for line in content.splitlines() if line.startswith("## ")]
        assert headers == ["## 2026-03-24", "## 2026-03-22", "## 2026-03-20", "## 2026-03-01"]
        assert content == (
            "## 2026-03-24\n\n" + e("c") + "\n"
            "## 2026-03-22\n\n" + e("b") + "\n"
            "## 2026-03-20\n\n" + e("a") + "\n"
            "## 2026-03-01\n\n" + e("z")
        )


def test_save_transcription_error_descarga_goes_to_pending():
    with tempfile.TemporaryDirectory() as tmpdir:
        path = save_transcription(
            tmpdir, url="https://www.tiktok.com/@_/video/1", text="Descarga fallida",
            dt=datetime(2026, 9, 11, 10, 0), slug="tiktok", estado="error_descarga", intentos=1,
        )
        assert os.path.dirname(path) == os.path.join(tmpdir, PENDING_DIR)
        content = _read(path)
        assert "estado: error_descarga" in content
        assert "intentos: 1" in content


# Syncthing (otro usuario) deja los ficheros 644 con la máscara ACL en r--: el bot
# no puede abrirlos para escribir, pero sí reemplazarlos porque tiene escritura en
# el directorio. Por eso todas las escrituras van por fichero temporal + rename.

def test_append_to_markdown_replaces_read_only_file():
    with tempfile.TemporaryDirectory() as tmpdir:
        path = os.path.join(tmpdir, "Software.md")
        with open(path, "w") as f:
            f.write("## 2026-11-26\n\n- antigua\n")
        os.chmod(path, 0o444)

        append_to_markdown(path, "- nueva\n", date_str="2026-11-27")

        with open(path) as f:
            content = f.read()
        assert content.index("- nueva") < content.index("- antigua")
        assert os.listdir(tmpdir) == ["Software.md"]
        assert os.stat(path).st_mode & 0o777 == 0o664


def test_update_estado_replaces_read_only_file():
    with tempfile.TemporaryDirectory() as vault:
        path = save_transcription(vault, url="u", text="t", dt=DT, slug="x")
        os.chmod(path, 0o444)

        update_estado(path, "error_llm", intentos=2)

        with open(path) as f:
            content = f.read()
        assert "estado: error_llm" in content
        assert "intentos: 2" in content
        assert os.listdir(os.path.dirname(path)) == [os.path.basename(path)]
