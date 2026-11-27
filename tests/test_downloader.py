# tests/test_downloader.py
import os
import tempfile
import pytest
from unittest.mock import patch, MagicMock
import json
from src.downloader import download_video, DurationExceeded, PhotoPost, _download_with_ytdlp


def test_download_url_calls_ytdlp():
    with tempfile.TemporaryDirectory() as tmpdir:
        parsed = {"type": "url", "url": "https://www.tiktok.com/@user/video/123"}
        with patch("src.downloader._download_with_ytdlp") as mock_yt:
            mock_yt.return_value = os.path.join(tmpdir, "video.mp4")
            result = download_video(parsed, tmpdir, bot_token="")
            mock_yt.assert_called_once_with(
                "https://www.tiktok.com/@user/video/123", tmpdir
            )
            assert result == os.path.join(tmpdir, "video.mp4")


def test_download_forwarded_video_calls_telegram():
    with tempfile.TemporaryDirectory() as tmpdir:
        parsed = {"type": "video", "file_id": "ABC123"}
        with patch("src.downloader.download_telegram_file") as mock_tg:
            expected_path = os.path.join(tmpdir, "ABC123.mp4")
            mock_tg.return_value = expected_path
            result = download_video(parsed, tmpdir, bot_token="TOKEN")
            mock_tg.assert_called_once_with("TOKEN", "ABC123", expected_path)
            assert result == expected_path


def test_download_url_skips_when_duration_exceeds_max():
    with tempfile.TemporaryDirectory() as tmpdir:
        parsed = {"type": "url", "url": "https://www.youtube.com/watch?v=abc"}
        with (
            patch("src.downloader._ytdlp_probe_duration", return_value=7200),
            patch("src.downloader._download_with_ytdlp") as mock_yt,
        ):
            with pytest.raises(DurationExceeded) as excinfo:
                download_video(parsed, tmpdir, bot_token="", max_duration_seconds=3600)
            assert excinfo.value.duration == 7200
            assert excinfo.value.max_duration == 3600
            mock_yt.assert_not_called()


def test_download_url_proceeds_when_within_max_duration():
    with tempfile.TemporaryDirectory() as tmpdir:
        parsed = {"type": "url", "url": "https://www.youtube.com/shorts/abc"}
        with (
            patch("src.downloader._ytdlp_probe_duration", return_value=45),
            patch("src.downloader._download_with_ytdlp", return_value=os.path.join(tmpdir, "v.mp4")) as mock_yt,
        ):
            result = download_video(parsed, tmpdir, bot_token="", max_duration_seconds=3600)
            mock_yt.assert_called_once()
            assert result.endswith("v.mp4")


def test_download_telegram_video_skips_when_duration_exceeds_max():
    with tempfile.TemporaryDirectory() as tmpdir:
        parsed = {"type": "video", "file_id": "ABC", "duration": 5000}
        with patch("src.downloader.download_telegram_file") as mock_tg:
            with pytest.raises(DurationExceeded):
                download_video(parsed, tmpdir, bot_token="TOKEN", max_duration_seconds=3600)
            mock_tg.assert_not_called()


def test_download_telegram_video_no_duration_metadata_proceeds():
    """If Telegram message lacks duration, we trust and download anyway."""
    with tempfile.TemporaryDirectory() as tmpdir:
        parsed = {"type": "video", "file_id": "ABC"}
        expected = os.path.join(tmpdir, "ABC.mp4")
        with patch("src.downloader.download_telegram_file", return_value=expected) as mock_tg:
            result = download_video(parsed, tmpdir, bot_token="TOKEN", max_duration_seconds=3600)
            mock_tg.assert_called_once()
            assert result == expected


def _run_result(returncode: int, stdout: str = "", stderr: str = "") -> MagicMock:
    return MagicMock(returncode=returncode, stdout=stdout, stderr=stderr)


def test_ytdlp_retries_on_transient_failure():
    """TikTok desafía IPs de datacenter a ratos: dos fallos y luego éxito."""
    with tempfile.TemporaryDirectory() as tmpdir:
        video = os.path.join(tmpdir, "123.mp4")
        open(video, "w").close()
        results = [
            _run_result(1, stderr="ERROR: Unexpected response from webpage request"),
            _run_result(1, stderr="ERROR: Unable to extract universal data for rehydration"),
            _run_result(0, stdout=video + "\n"),
        ]
        with (
            patch("src.downloader.subprocess.run", side_effect=results) as mock_run,
            patch("src.downloader.time.sleep") as mock_sleep,
        ):
            assert _download_with_ytdlp("https://www.tiktok.com/v/1", tmpdir) == video
            assert mock_run.call_count == 3
            assert mock_sleep.call_count == 2


def test_ytdlp_raises_after_exhausted_retries():
    with tempfile.TemporaryDirectory() as tmpdir:
        with (
            patch(
                "src.downloader.subprocess.run",
                side_effect=[_run_result(1, stderr="ERROR: bloqueo")] * 3,
            ) as mock_run,
            patch("src.downloader.time.sleep"),
        ):
            with pytest.raises(RuntimeError, match="yt-dlp failed"):
                _download_with_ytdlp("https://www.tiktok.com/v/1", tmpdir)
            assert mock_run.call_count == 3


def test_download_url_no_max_duration_skips_probe():
    with tempfile.TemporaryDirectory() as tmpdir:
        parsed = {"type": "url", "url": "https://www.tiktok.com/v/1"}
        with (
            patch("src.downloader._ytdlp_probe_duration") as mock_probe,
            patch("src.downloader._download_with_ytdlp", return_value=os.path.join(tmpdir, "v.mp4")),
        ):
            download_video(parsed, tmpdir, bot_token="")
            mock_probe.assert_not_called()


PHOTO_ERR = (
    "WARNING: [generic] Falling back on generic information extractor\n"
    "ERROR: Unsupported URL: https://www.tiktok.com/@unverkalt/photo/7688406159253851425?_r=1&_t=x\n"
)


def test_tiktok_photo_post_raises_photo_post_with_music_metadata():
    """yt-dlp no soporta /photo/, pero la misma URL como /video/ da los metadatos
    (la canción del post): se devuelven como texto en lugar de reintentar."""
    meta = {
        "channel": "Unverkalt", "uploader": "unverkalt",
        "track": "Les fleurs de la vanité", "artists": ["Unverkalt"],
        "album": "L'origine du monde", "description": "#doommetal #avantgarde",
    }
    with tempfile.TemporaryDirectory() as tmpdir:
        results = [_run_result(1, stderr=PHOTO_ERR), _run_result(0, stdout=json.dumps(meta))]
        with (
            patch("src.downloader.subprocess.run", side_effect=results) as mock_run,
            patch("src.downloader.time.sleep") as mock_sleep,
        ):
            with pytest.raises(PhotoPost) as exc:
                _download_with_ytdlp("https://vm.tiktok.com/ZN8rNePav/", tmpdir)

        assert mock_run.call_count == 2
        mock_sleep.assert_not_called()
        assert "https://www.tiktok.com/@unverkalt/video/7688406159253851425" in mock_run.call_args.args[0]
        text = exc.value.text
        assert "Les fleurs de la vanité" in text
        assert "Unverkalt" in text
        assert "L'origine du monde" in text
        assert "#doommetal" in text


def test_tiktok_photo_post_with_original_sound():
    meta = {"channel": "Apewards", "uploader": "apewards", "track": "Originalton",
            "artists": ["Apewards"], "description": "Heavy blues"}
    with tempfile.TemporaryDirectory() as tmpdir:
        results = [_run_result(1, stderr=PHOTO_ERR), _run_result(0, stdout=json.dumps(meta))]
        with patch("src.downloader.subprocess.run", side_effect=results):
            with pytest.raises(PhotoPost) as exc:
                _download_with_ytdlp("https://vm.tiktok.com/x/", tmpdir)

        assert "sonido original de Apewards" in exc.value.text
        assert "Originalton" not in exc.value.text
