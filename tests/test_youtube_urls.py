import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.services.youtube import download_youtube_video, is_youtube_url


class YouTubeUrlTests(unittest.TestCase):
    def test_accepts_watch_url(self):
        self.assertTrue(is_youtube_url("https://www.youtube.com/watch?v=abc123"))

    def test_accepts_shorts_url(self):
        self.assertTrue(is_youtube_url("https://youtube.com/shorts/abc123"))

    def test_accepts_short_domain(self):
        self.assertTrue(is_youtube_url("https://youtu.be/abc123"))

    def test_accepts_music_youtube_domain(self):
        self.assertTrue(is_youtube_url("https://music.youtube.com/watch?v=abc123"))

    def test_video_download_prefers_h264_aac_and_faststart(self):
        with tempfile.TemporaryDirectory() as temp:
            captured = {}

            class FakeYDL:
                def __init__(self, options):
                    captured.update(options)

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return None

                def download(self, urls):
                    template = captured["outtmpl"]
                    path = Path(
                        template
                        .replace("%(title).120B", "test-video")
                        .replace("%(id)s", "abc123")
                        .replace("%(ext)s", "mp4")
                    )
                    path.write_bytes(b"video")

            with patch("app.services.youtube.yt_dlp.YoutubeDL", FakeYDL), patch(
                "app.services.youtube.shutil.which", return_value="/usr/bin/node"
            ):
                media = download_youtube_video(
                    "https://music.youtube.com/watch?v=abc123",
                    720,
                    Path(temp),
                    50,
                )
            self.assertIn("vcodec^=avc1", captured["format"])
            self.assertIn("acodec^=mp4a", captured["format"])
            self.assertEqual(captured["concurrent_fragment_downloads"], 4)
            self.assertEqual(
                captured["postprocessor_args"]["Merger+ffmpeg_o"],
                ["-movflags", "+faststart"],
            )
            self.assertTrue(media.path.exists())

    def test_rejects_lookalike_host(self):
        self.assertFalse(is_youtube_url("https://youtube.com.example.org/watch?v=abc"))

    def test_rejects_non_https_scheme(self):
        self.assertFalse(is_youtube_url("javascript://youtube.com/watch?v=abc"))

    def test_rejects_credentials_in_url(self):
        self.assertFalse(is_youtube_url("https://user:pass@youtube.com/watch?v=abc"))


if __name__ == "__main__":
    unittest.main()
