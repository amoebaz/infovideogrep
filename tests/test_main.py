import os
import tempfile
from unittest.mock import patch
from src.main import process_message
from src.downloader import DurationExceeded, PhotoPost
from src.obsidian import PENDING_DIR, PROCESSED_DIR


CATEGORIES = [
    {"name": "Software", "icon": "🖥️"},
    {"name": "Serie", "icon": "📺"},
    {"name": "Película", "icon": "🎬"},
    {"name": "IA", "icon": "🤖"},
]

LLM_CONFIG = {"base_url": "http://localhost:11434/v1", "api_key": "", "model": "test"}


def _markdown_config(tmpdir):
    return {
        "vault_inbox_dir": os.path.join(tmpdir, "VideoInbox"),
        "summary_files": [
            {"file": "Series y Películas.md", "categories": ["Serie", "Película"]},
            {"file": "Software.md", "categories": ["Software"]},
            {"file": "IA.md", "categories": ["IA"]},
        ],
        "default_summary_file": "Otros.md",
    }


def _only_file(directory):
    files = os.listdir(directory)
    assert len(files) == 1, f"expected 1 file in {directory}, got {files}"
    with open(os.path.join(directory, files[0])) as f:
        return files[0], f.read()


def _run(parsed, markdown_config, tmpdir, **kwargs):
    return process_message(
        parsed=parsed,
        bot_token="TOKEN",
        whisper_model="medium",
        llm_config=kwargs.pop("llm_config", LLM_CONFIG),
        markdown_config=markdown_config,
        tmp_dir=tmpdir,
        categories=CATEGORIES,
        **kwargs,
    )


def test_success_writes_summary_and_archives_transcription():
    parsed = {"type": "url", "url": "https://www.tiktok.com/@user/video/123"}
    items = [{"category": "Software", "name": "Cursor", "description": "Editor con IA"}]

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        with (
            patch("src.main.download_video", return_value="/tmp/fake.mp4"),
            patch("src.main.transcribe", return_value="Hablamos de Cursor"),
            patch("src.main.extract_data", return_value=items),
        ):
            _run(parsed, md, tmpdir)

        with open(os.path.join(md["vault_inbox_dir"], "Software.md")) as f:
            summary = f.read()
        assert "Cursor" in summary
        assert "🖥️" in summary
        assert parsed["url"] in summary

        pending = os.path.join(md["vault_inbox_dir"], PENDING_DIR)
        assert os.listdir(pending) == []
        name, content = _only_file(os.path.join(md["vault_inbox_dir"], PROCESSED_DIR))
        assert "tiktok" in name
        assert "estado: procesada" in content
        assert "Hablamos de Cursor" in content


def test_items_split_across_summary_files():
    parsed = {"type": "url", "url": "https://youtu.be/abc"}
    items = [
        {"category": "Serie", "name": "Severance", "description": "Thriller"},
        {"category": "Software", "name": "Zed", "description": "Editor"},
        {"category": "Receta", "name": "Tortilla", "description": "Patata"},
    ]

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        with (
            patch("src.main.download_video", return_value="/tmp/fake.mp4"),
            patch("src.main.transcribe", return_value="texto"),
            patch("src.main.extract_data", return_value=items),
        ):
            _run(parsed, md, tmpdir)

        vault = md["vault_inbox_dir"]
        with open(os.path.join(vault, "Series y Películas.md")) as f:
            assert "Severance" in f.read()
        with open(os.path.join(vault, "Software.md")) as f:
            assert "Zed" in f.read()
        with open(os.path.join(vault, "Otros.md")) as f:
            assert "Tortilla" in f.read()


def test_llm_failure_leaves_pending_with_error_state():
    parsed = {"type": "url", "url": "https://www.tiktok.com/@user/video/789"}

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        with (
            patch("src.main.download_video", return_value="/tmp/fake.mp4"),
            patch("src.main.transcribe", return_value="Hablamos de algo interesante"),
            patch("src.main.extract_data", side_effect=Exception("LLM down")),
        ):
            _run(parsed, md, tmpdir)

        _, content = _only_file(os.path.join(md["vault_inbox_dir"], PENDING_DIR))
        assert "estado: error_llm" in content
        assert "intentos: 1" in content
        assert "Hablamos de algo interesante" in content
        assert not os.path.exists(os.path.join(md["vault_inbox_dir"], "Software.md"))


def test_empty_transcription_archived_with_state():
    parsed = {"type": "url", "url": "https://www.tiktok.com/@user/video/456"}

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        with (
            patch("src.main.download_video", return_value="/tmp/fake.mp4"),
            patch("src.main.transcribe", return_value=""),
        ):
            _run(parsed, md, tmpdir)

        _, content = _only_file(os.path.join(md["vault_inbox_dir"], PROCESSED_DIR))
        assert "estado: transcripcion_vacia" in content
        assert parsed["url"] in content


def test_duration_exceeded_archived_with_state():
    parsed = {"type": "url", "url": "https://www.youtube.com/watch?v=longone"}

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        with (
            patch("src.main.download_video", side_effect=DurationExceeded(7200, 3600)),
            patch("src.main.transcribe") as mock_tr,
        ):
            _run(parsed, md, tmpdir, max_duration_seconds=3600)
            mock_tr.assert_not_called()

        _, content = _only_file(os.path.join(md["vault_inbox_dir"], PROCESSED_DIR))
        assert "estado: duracion_excedida" in content
        assert "120 min" in content
        assert "60 min" in content


def test_llm_chain_second_model_succeeds():
    parsed = {"type": "url", "url": "https://www.tiktok.com/@user/video/555"}
    llm_config = {
        "base_url": "https://openrouter.ai/api/v1",
        "api_key": "key",
        "models": ["broken/model:free", "working/model:free"],
    }
    items = [{"category": "Software", "name": "Zed", "description": "Editor rápido"}]

    def mock_extract(text, config, category_names):
        if config["model"] == "working/model:free":
            return items
        raise Exception("404 No endpoints found")

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        with (
            patch("src.main.download_video", return_value="/tmp/fake.mp4"),
            patch("src.main.transcribe", return_value="Hablamos de Zed"),
            patch("src.main.extract_data", side_effect=mock_extract),
        ):
            _run(parsed, md, tmpdir, llm_config=llm_config)

        with open(os.path.join(md["vault_inbox_dir"], "Software.md")) as f:
            assert "Zed" in f.read()
        assert os.listdir(os.path.join(md["vault_inbox_dir"], PENDING_DIR)) == []


def test_fallback_llm_succeeds():
    parsed = {"type": "url", "url": "https://www.tiktok.com/@user/video/999"}
    llm_config = {"base_url": "https://openrouter.ai/api/v1", "api_key": "key", "model": "remote"}
    fallback_config = {"base_url": "http://localhost:11434/v1", "api_key": "", "model": "qwen2.5:3b"}
    items = [{"category": "Software", "name": "Neovim", "description": "Editor de terminal"}]

    call_count = 0
    def mock_extract(text, config, category_names):
        nonlocal call_count
        call_count += 1
        if call_count <= 2:
            raise Exception("OpenRouter overloaded")
        return items

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        with (
            patch("src.main.download_video", return_value="/tmp/fake.mp4"),
            patch("src.main.transcribe", return_value="Hablamos de Neovim"),
            patch("src.main.extract_data", side_effect=mock_extract),
            patch("src.main._ensure_ollama_running"),
        ):
            _run(parsed, md, tmpdir, llm_config=llm_config, llm_fallback_config=fallback_config)

        with open(os.path.join(md["vault_inbox_dir"], "Software.md")) as f:
            assert "Neovim" in f.read()


def test_llm_succeeds_on_retry():
    parsed = {"type": "url", "url": "https://www.tiktok.com/@user/video/101"}
    items = [{"category": "Software", "name": "Docker", "description": "Contenedores"}]

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        with (
            patch("src.main.download_video", return_value="/tmp/fake.mp4"),
            patch("src.main.transcribe", return_value="Hablamos de Docker"),
            patch("src.main.extract_data", side_effect=[Exception("timeout"), items]),
        ):
            _run(parsed, md, tmpdir)

        with open(os.path.join(md["vault_inbox_dir"], "Software.md")) as f:
            assert "Docker" in f.read()


def test_no_items_archives_without_summary():
    """LLM responde pero sin items relevantes — se archiva sin escribir resúmenes."""
    parsed = {"type": "url", "url": "https://www.tiktok.com/@user/video/222"}

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        with (
            patch("src.main.download_video", return_value="/tmp/fake.mp4"),
            patch("src.main.transcribe", return_value="bla bla sin contenido"),
            patch("src.main.extract_data", return_value=[]),
        ):
            _run(parsed, md, tmpdir)

        _, content = _only_file(os.path.join(md["vault_inbox_dir"], PROCESSED_DIR))
        assert "estado: procesada" in content
        assert not os.path.exists(os.path.join(md["vault_inbox_dir"], "Software.md"))


def test_forwarded_video_no_url():
    parsed = {"type": "video", "file_id": "ABC123"}
    items = [{"category": "Serie", "name": "Lost", "description": "Misterio en isla"}]

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        with (
            patch("src.main.download_video", return_value="/tmp/fake.mp4"),
            patch("src.main.transcribe", return_value="Hablamos de Lost"),
            patch("src.main.extract_data", return_value=items),
        ):
            _run(parsed, md, tmpdir)

        with open(os.path.join(md["vault_inbox_dir"], "Series y Películas.md")) as f:
            summary = f.read()
        assert "Lost" in summary
        assert "video reenviado sin enlace" in summary
        name, _ = _only_file(os.path.join(md["vault_inbox_dir"], PROCESSED_DIR))
        assert "telegram" in name


def test_process_urls_from_file():
    from src.main import process_urls

    items = [{"category": "Software", "name": "Cursor", "description": "Editor con IA"}]

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        urls_file = os.path.join(tmpdir, "urls.txt")
        with open(urls_file, "w", encoding="utf-8") as f:
            f.write(
                "https://www.tiktok.com/@user/video/1\n"
                "\n"
                "# comentario\n"
                "https://youtu.be/abc\n"
            )
        config = {
            "telegram": {"bot_token": "TOKEN", "offset_file": os.path.join(tmpdir, "offset.txt")},
            "whisper": {"model": "medium"},
            "llm": LLM_CONFIG,
            "markdown": md,
            "categories": CATEGORIES,
        }

        with (
            patch("src.main.download_video", return_value="/tmp/fake.mp4") as mock_dl,
            patch("src.main.transcribe", return_value="Hablamos de Cursor"),
            patch("src.main.extract_data", return_value=items),
        ):
            count = process_urls(config, urls_file)

        assert count == 2
        assert mock_dl.call_count == 2
        with open(os.path.join(md["vault_inbox_dir"], "Software.md"), encoding="utf-8") as f:
            content = f.read()
        assert "https://www.tiktok.com/@user/video/1" in content
        assert "https://youtu.be/abc" in content
        processed = os.listdir(os.path.join(md["vault_inbox_dir"], PROCESSED_DIR))
        assert len(processed) == 2


def test_process_urls_continues_after_failure():
    from src.main import process_urls

    items = [{"category": "Software", "name": "Zed", "description": "Editor"}]

    def mock_download(parsed, tmp_dir, bot_token, max_duration_seconds=None):
        if "malo" in parsed["url"]:
            raise RuntimeError("download failed")
        return "/tmp/fake.mp4"

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        urls_file = os.path.join(tmpdir, "urls.txt")
        with open(urls_file, "w", encoding="utf-8") as f:
            f.write("https://youtu.be/malo\nhttps://youtu.be/bueno\n")
        config = {
            "telegram": {"bot_token": "TOKEN", "offset_file": os.path.join(tmpdir, "offset.txt")},
            "whisper": {"model": "medium"},
            "llm": LLM_CONFIG,
            "markdown": md,
            "categories": CATEGORIES,
        }

        with (
            patch("src.main.download_video", side_effect=mock_download),
            patch("src.main.transcribe", return_value="Hablamos de Zed"),
            patch("src.main.extract_data", return_value=items),
        ):
            count = process_urls(config, urls_file)

        assert count == 1
        with open(os.path.join(md["vault_inbox_dir"], "Software.md"), encoding="utf-8") as f:
            assert "https://youtu.be/bueno" in f.read()


def test_download_failure_saves_pending_note_with_url():
    """Si yt-dlp falla (TikTok bloqueando la IP, etc.) el vídeo no se pierde:
    queda una nota en Pendientes/ con estado error_descarga y la URL."""
    parsed = {"type": "url", "url": "https://www.tiktok.com/@_/video/7677196178500373782"}

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        with (
            patch("src.main.download_video", side_effect=RuntimeError("yt-dlp failed: Unexpected response")),
            patch("src.main.transcribe") as mock_tr,
        ):
            status = _run(parsed, md, tmpdir)
            mock_tr.assert_not_called()

        assert status == "error_descarga"
        name, content = _only_file(os.path.join(md["vault_inbox_dir"], PENDING_DIR))
        assert "tiktok" in name
        assert "estado: error_descarga" in content
        assert "intentos: 1" in content
        assert f"url: {parsed['url']}" in content
        assert "Unexpected response" in content
        assert not os.path.exists(os.path.join(md["vault_inbox_dir"], PROCESSED_DIR))


def test_process_message_returns_status():
    items = [{"category": "Software", "name": "Cursor", "description": "Editor con IA"}]
    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        with (
            patch("src.main.download_video", return_value="/tmp/fake.mp4"),
            patch("src.main.transcribe", return_value="Hablamos de Cursor"),
            patch("src.main.extract_data", return_value=items),
        ):
            assert _run({"type": "url", "url": "https://youtu.be/ok"}, md, tmpdir) == "procesada"
        with (
            patch("src.main.download_video", return_value="/tmp/fake.mp4"),
            patch("src.main.transcribe", return_value="texto"),
            patch("src.main.extract_data", side_effect=Exception("LLM down")),
        ):
            assert _run({"type": "url", "url": "https://youtu.be/llm"}, md, tmpdir) == "error_llm"


def _config(tmpdir, md):
    return {
        "telegram": {"bot_token": "TOKEN", "offset_file": os.path.join(tmpdir, "offset.txt")},
        "whisper": {"model": "medium"},
        "llm": LLM_CONFIG,
        "markdown": md,
        "categories": CATEGORIES,
    }


def _write_failed_note(vault, name, url, intentos=1):
    pending = os.path.join(vault, PENDING_DIR)
    os.makedirs(pending, exist_ok=True)
    path = os.path.join(pending, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(
            "---\n"
            "fecha: 2026-09-10T15:40:17\n"
            f"url: {url}\n"
            "estado: error_descarga\n"
            f"intentos: {intentos}\n"
            "---\n\n# Transcripción\n\nDescarga fallida: yt-dlp failed\n"
        )
    return path


def test_retry_failed_downloads_success_replaces_note():
    from src.main import retry_failed_downloads

    items = [{"category": "Software", "name": "Cursor", "description": "Editor con IA"}]
    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        vault = md["vault_inbox_dir"]
        url = "https://www.tiktok.com/@_/video/111"
        old = _write_failed_note(vault, "2026-09-10 15-40 - tiktok.md", url)
        # Una nota error_llm normal no debe tocarse.
        llm_note = os.path.join(vault, PENDING_DIR, "2026-09-10 16-00 - instagram.md")
        with open(llm_note, "w", encoding="utf-8") as f:
            f.write("---\nfecha: x\nurl: https://instagram.com/reel/x\nestado: error_llm\nintentos: 1\n---\n\ntexto\n")

        with (
            patch("src.main.download_video", return_value="/tmp/fake.mp4") as mock_dl,
            patch("src.main.transcribe", return_value="Hablamos de Cursor"),
            patch("src.main.extract_data", return_value=items),
        ):
            count = retry_failed_downloads(_config(tmpdir, md))

        assert count == 1
        assert mock_dl.call_args.args[0] == {"type": "url", "url": url}
        assert not os.path.exists(old)
        assert os.path.exists(llm_note)
        assert os.listdir(os.path.join(vault, PENDING_DIR)) == [os.path.basename(llm_note)]
        _, processed = _only_file(os.path.join(vault, PROCESSED_DIR))
        assert "estado: procesada" in processed
        with open(os.path.join(vault, "Software.md"), encoding="utf-8") as f:
            assert url in f.read()


def test_retry_failed_downloads_failure_increments_intentos():
    from src.main import retry_failed_downloads

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        vault = md["vault_inbox_dir"]
        url = "https://www.tiktok.com/@_/video/222"
        _write_failed_note(vault, "2026-09-10 15-40 - tiktok.md", url, intentos=2)

        with patch("src.main.download_video", side_effect=RuntimeError("yt-dlp failed: bloqueo")):
            count = retry_failed_downloads(_config(tmpdir, md))

        assert count == 0
        # Sigue habiendo UNA sola nota de fallo, con el contador incrementado.
        _, content = _only_file(os.path.join(vault, PENDING_DIR))
        assert "estado: error_descarga" in content
        assert "intentos: 3" in content
        assert f"url: {url}" in content


def test_retry_failed_downloads_nothing_to_do():
    from src.main import retry_failed_downloads

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        with patch("src.main.download_video") as mock_dl:
            assert retry_failed_downloads(_config(tmpdir, md)) == 0
            mock_dl.assert_not_called()


def test_run_watch_survives_poll_errors():
    """Un fallo de red/DNS en getUpdates no debe tumbar el proceso."""
    from src.main import run_watch

    with (
        patch("src.main.poll_once", side_effect=[Exception("Name or service not known"), 1, KeyboardInterrupt()]) as mock_poll,
        patch("src.main.time.sleep") as mock_sleep,
    ):
        run_watch({}, interval=60)

    assert mock_poll.call_count == 3
    assert mock_sleep.call_count == 2


def test_llm_providers_chain_in_order_skipping_providers_without_key():
    parsed = {"type": "url", "url": "https://www.tiktok.com/@user/video/777"}
    llm_config = {
        "timeout": 45,
        "providers": [
            {"name": "groq", "base_url": "https://groq/v1", "api_key": "g", "models": ["g1"]},
            {"name": "nvidia", "base_url": "https://nim/v1", "api_key": "", "models": ["n1"]},
            {"name": "openrouter", "base_url": "https://or/v1", "api_key": "o", "models": ["o1", "o2"]},
        ],
    }
    items = [{"category": "Software", "name": "Helix", "description": "Editor modal"}]
    calls = []

    def mock_extract(text, config, category_names):
        calls.append((config["base_url"], config["api_key"], config["model"], config.get("timeout")))
        if config["model"] == "o2":
            return items
        raise Exception("429")

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        with (
            patch("src.main.download_video", return_value="/tmp/fake.mp4"),
            patch("src.main.transcribe", return_value="Hablamos de Helix"),
            patch("src.main.extract_data", side_effect=mock_extract),
        ):
            _run(parsed, md, tmpdir, llm_config=llm_config)

        with open(os.path.join(md["vault_inbox_dir"], "Software.md")) as f:
            assert "Helix" in f.read()

    # Dos intentos por modelo; nvidia se salta por no tener clave.
    assert [c[2] for c in calls] == ["g1", "g1", "o1", "o1", "o2"]
    assert calls[0] == ("https://groq/v1", "g", "g1", 45)
    assert calls[-1] == ("https://or/v1", "o", "o2", 45)


def test_retry_failed_downloads_failure_keeps_original_date():
    """Un reintento fallido no debe hacer pasar por nuevo un vídeo de hace meses."""
    from src.main import retry_failed_downloads

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        vault = md["vault_inbox_dir"]
        _write_failed_note(vault, "2026-09-10 15-40 - tiktok.md", "https://www.tiktok.com/@_/video/333")

        with patch("src.main.download_video", side_effect=RuntimeError("Unsupported URL")):
            retry_failed_downloads(_config(tmpdir, md))

        name, content = _only_file(os.path.join(vault, PENDING_DIR))
        assert name == "2026-09-10 15-40 - tiktok.md"
        assert "fecha: 2026-09-10T15:40:17" in content
        assert "intentos: 2" in content


def test_retry_failed_downloads_success_keeps_original_date():
    from src.main import retry_failed_downloads

    items = [{"category": "Software", "name": "Zed", "description": "Editor"}]
    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        vault = md["vault_inbox_dir"]
        _write_failed_note(vault, "2026-09-10 15-40 - tiktok.md", "https://www.tiktok.com/@_/video/444")

        with (
            patch("src.main.download_video", return_value="/tmp/fake.mp4"),
            patch("src.main.transcribe", return_value="Hablamos de Zed"),
            patch("src.main.extract_data", return_value=items),
        ):
            retry_failed_downloads(_config(tmpdir, md))

        name, content = _only_file(os.path.join(vault, PROCESSED_DIR))
        assert name == "2026-09-10 15-40 - tiktok.md"
        assert "fecha: 2026-09-10T15:40:17" in content
        with open(os.path.join(vault, "Software.md"), encoding="utf-8") as f:
            assert "## 2026-09-10" in f.read()


def test_photo_post_skips_transcription_and_extracts_from_metadata():
    parsed = {"type": "url", "url": "https://vm.tiktok.com/ZN8rNePav/"}
    items = [{"category": "Música", "name": "Unverkalt", "description": "Doom metal"}]
    texto = "Post de fotos de TikTok. Música: «Les fleurs de la vanité» de Unverkalt."
    categories = CATEGORIES + [{"name": "Música", "icon": "🎵"}]

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        with (
            patch("src.main.download_video", side_effect=PhotoPost(texto)),
            patch("src.main.transcribe") as mock_tr,
            patch("src.main.extract_data", return_value=items) as mock_ex,
        ):
            status = process_message(
                parsed=parsed, bot_token="T", whisper_model="medium", llm_config=LLM_CONFIG,
                markdown_config=md, tmp_dir=tmpdir, categories=categories,
            )

        assert status == "procesada"
        mock_tr.assert_not_called()
        assert mock_ex.call_args.args[0] == texto
        _, content = _only_file(os.path.join(md["vault_inbox_dir"], PROCESSED_DIR))
        assert "Les fleurs de la vanité" in content
        with open(os.path.join(md["vault_inbox_dir"], "Otros.md"), encoding="utf-8") as f:
            assert "Unverkalt" in f.read()


SCREEN_CONFIG = {"models": [{"provider": "nvidia", "model": "vl"}]}


def test_screen_text_is_added_to_transcription_and_extraction():
    parsed = {"type": "url", "url": "https://www.tiktok.com/@diasalternos/video/1"}
    items = [{"category": "Software", "name": "Pendulum", "description": "Banda"}]

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        with (
            patch("src.main.download_video", return_value="/tmp/fake.mp4"),
            patch("src.main.transcribe", return_value="Si te flipan Prodigy"),
            patch("src.main.extract_screen_text", return_value="PENDULUM\nTHE QEMISTS") as mock_st,
            patch("src.main.extract_data", return_value=items) as mock_ex,
        ):
            _run(parsed, md, tmpdir, screen_text_config=SCREEN_CONFIG)

        texto = mock_ex.call_args.args[0]
        assert texto.startswith("Si te flipan Prodigy")
        assert "Texto en pantalla" in texto and "THE QEMISTS" in texto
        assert mock_st.call_args.args[0] == "/tmp/fake.mp4"
        _, content = _only_file(os.path.join(md["vault_inbox_dir"], PROCESSED_DIR))
        assert "THE QEMISTS" in content


def test_video_without_speech_but_with_screen_text_is_processed():
    parsed = {"type": "url", "url": "https://www.tiktok.com/@x/video/2"}
    items = [{"category": "Software", "name": "Aphex Twin", "description": "Banda"}]

    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        with (
            patch("src.main.download_video", return_value="/tmp/fake.mp4"),
            patch("src.main.transcribe", return_value=""),
            patch("src.main.extract_screen_text", return_value="APHEX TWIN"),
            patch("src.main.extract_data", return_value=items),
        ):
            status = _run(parsed, md, tmpdir, screen_text_config=SCREEN_CONFIG)

        assert status == "procesada"


def test_without_screen_text_config_vision_is_not_called():
    parsed = {"type": "url", "url": "https://www.tiktok.com/@x/video/3"}
    with tempfile.TemporaryDirectory() as tmpdir:
        md = _markdown_config(tmpdir)
        with (
            patch("src.main.download_video", return_value="/tmp/fake.mp4"),
            patch("src.main.transcribe", return_value="Hablamos de Zed"),
            patch("src.main.extract_screen_text") as mock_st,
            patch("src.main.extract_data", return_value=[]),
        ):
            _run(parsed, md, tmpdir)
        mock_st.assert_not_called()
