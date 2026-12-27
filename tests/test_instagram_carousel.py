import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.services.instagram import (
    InstagramAccessError,
    _collect_media_files,
    _entry_media_types,
    _iter_entries,
    download_instagram_media,
    inspect_instagram_url,
)


class InstagramPublicPipelineTests(unittest.TestCase):
    def test_playlist_entries_keep_image_and_video_types(self):
        info = {
            "_type": "playlist",
            "entries": [
                {"id": "1", "thumbnails": [{"url": "https://cdn.example/one.jpg"}]},
                {"id": "2", "formats": [{"url": "https://cdn.example/two.mp4", "vcodec": "h264", "height": 1080}]},
                {"id": "3", "thumbnails": [{"url": "https://cdn.example/three.jpg"}]},
            ],
        }
        entries = _iter_entries(info)
        self.assertEqual(len(entries), 3)
        self.assertIn("image", _entry_media_types(entries[0]))
        self.assertIn("video", _entry_media_types(entries[1]))
        self.assertIn("image", _entry_media_types(entries[2]))

    def test_inspect_reports_mixed_carousel_and_all_video_heights(self):
        fake_info = {
            "_type": "playlist",
            "title": "Carousel",
            "uploader": "creator",
            "entries": [
                {"thumbnails": [{"url": "https://cdn.example/one.jpg", "width": 1080, "height": 1080}]},
                {"formats": [{"height": 720, "vcodec": "h264"}]},
                {"thumbnails": [{"url": "https://cdn.example/three.jpg", "width": 1080, "height": 1080}]},
            ],
        }

        class FakeYDL:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            def extract_info(self, *args, **kwargs):
                return fake_info

        with patch("app.services.instagram.yt_dlp.YoutubeDL", return_value=FakeYDL()):
            result = inspect_instagram_url("https://instagram.com/p/ABC123/", 240)

        self.assertEqual(result.item_count, 3)
        self.assertEqual(result.media_types, ("image", "video"))
        self.assertEqual(result.available_heights, (720,))

    def test_collect_media_files_preserves_numeric_carousel_order(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ("010-photo.jpg", "002-photo.jpg", "001-photo.jpg"):
                (root / name).write_bytes(b"image")
            found = _collect_media_files(root)
            self.assertEqual(
                [item.name for item in found],
                ["001-photo.jpg", "002-photo.jpg", "010-photo.jpg"],
            )

    def test_collect_media_files_recurses_and_ignores_parts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            nested = root / "carousel"
            nested.mkdir()
            (root / "001.mp4").write_bytes(b"video")
            (nested / "002.jpg").write_bytes(b"image")
            (nested / "003.part").write_bytes(b"partial")
            found = _collect_media_files(root)
            self.assertEqual([item.suffix for item in found], [".mp4", ".jpg"])

    def test_gallery_dl_downloads_mixed_carousel_without_account_cookies(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)

            def fake_gallery_dl(command, **kwargs):
                directory = Path(command[command.index("--directory") + 1])
                (directory / "001-photo-a.jpg").write_bytes(b"photo-a")
                (directory / "002-video.mp4").write_bytes(b"video")
                (directory / "003-photo-b.jpg").write_bytes(b"photo-b")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with patch(
                "app.services.instagram.subprocess.run",
                side_effect=fake_gallery_dl,
            ) as run:
                result = download_instagram_media(
                    "https://instagram.com/p/ABC123/",
                    None,
                    root,
                    50,
                )

            self.assertEqual(len(result.paths), 3)
            self.assertEqual(
                [path.suffix for path in result.paths],
                [".jpg", ".mp4", ".jpg"],
            )
            command = run.call_args.args[0]
            self.assertIn("--config-ignore", command)
            self.assertIn("--no-input", command)
            self.assertNotIn("--cookies", command)
            self.assertNotIn("--cookies-from-browser", command)
            self.assertEqual(command[-1], "https://instagram.com/p/ABC123/")

    def test_partial_carousel_keeps_successfully_downloaded_items(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)

            def fake_gallery_dl(command, **kwargs):
                directory = Path(command[command.index("--directory") + 1])
                (directory / "001-photo.jpg").write_bytes(b"photo")
                (directory / "002-video.mp4").write_bytes(b"video")
                return SimpleNamespace(
                    returncode=4,
                    stdout="",
                    stderr="Instagram: one carousel item unavailable",
                )

            with patch(
                "app.services.instagram.subprocess.run",
                side_effect=fake_gallery_dl,
            ):
                result = download_instagram_media(
                    "https://instagram.com/p/ABC123/",
                    None,
                    root,
                    50,
                )

            self.assertEqual(len(result.paths), 2)
            self.assertIsNotNone(result.warning)
            self.assertTrue(all(path.exists() for path in result.paths))

    def test_ytdlp_fallback_downloads_public_reel_video(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)

            def fake_gallery_dl(command, **kwargs):
                return SimpleNamespace(
                    returncode=1,
                    stdout="",
                    stderr="gallery extractor did not find video formats",
                )

            ytdlp_calls = []

            class FakeYDL:
                def __init__(self, options):
                    self.options = options
                    ytdlp_calls.append(options)

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return None

                def download(self, urls):
                    out = self.options["outtmpl"]
                    path = Path(out.replace("%(id)s", "REEL123").replace("%(ext)s", "mp4"))
                    path.write_bytes(b"public-video")

            with patch(
                "app.services.instagram.subprocess.run",
                side_effect=fake_gallery_dl,
            ), patch(
                "app.services.instagram.yt_dlp.YoutubeDL",
                FakeYDL,
            ):
                result = download_instagram_media(
                    "https://instagram.com/reel/ABC123/",
                    None,
                    root,
                    50,
                )

            self.assertEqual(len(result.paths), 1)
            self.assertEqual(result.paths[0].suffix, ".mp4")
            self.assertIsNone(result.warning)
            self.assertEqual(len(ytdlp_calls), 1)

    def test_photo_post_does_not_run_video_only_ytdlp_fallback(self):
        with tempfile.TemporaryDirectory() as temp:
            def fake_gallery_dl(command, **kwargs):
                return SimpleNamespace(
                    returncode=4,
                    stdout="",
                    stderr="Instagram: HttpError: '401 Unauthorized'",
                )

            with patch(
                "app.services.instagram.subprocess.run",
                side_effect=fake_gallery_dl,
            ), patch(
                "app.services.instagram._download_video_with_ytdlp",
                side_effect=AssertionError("photo posts must not use video-only fallback"),
            ) as video_fallback:
                with self.assertRaises(InstagramAccessError) as caught:
                    download_instagram_media(
                        "https://instagram.com/p/ABC123/",
                        None,
                        Path(temp),
                        50,
                    )

            video_fallback.assert_not_called()
            self.assertIn("401", str(caught.exception))
            self.assertIn("video yo'q degani emas", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
