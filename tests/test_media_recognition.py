import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from app.services.media_recognition import (
    MusicRecognitionError,
    _find_downloadable_soundcloud_url,
    _normalize,
    _similarity,
    identify_song,
    search_soundcloud_versions,
)


class FakeShazam:
    def __init__(self, **kwargs):
        self.options = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def recognize(self, audio_sample):
        self.audio_sample = audio_sample
        return {
            "track": {
                "title": "Golden Brown",
                "subtitle": "The Stranglers",
                "url": "https://www.shazam.com/track/example",
                "images": {"coverarthq": "https://example.org/cover.jpg"},
            }
        }


class MediaRecognitionTests(unittest.IsolatedAsyncioTestCase):
    async def test_shazam_identifies_title_and_artist_without_api_token(self):
        with patch("app.services.media_recognition.Shazam", FakeShazam):
            result = await identify_song(b"12-second-audio-sample")
        self.assertEqual(result["title"], "Golden Brown")
        self.assertEqual(result["artist"], "The Stranglers")
        self.assertEqual(result["track_url"], "https://www.shazam.com/track/example")

    async def test_empty_sample_returns_clear_error(self):
        with self.assertRaises(MusicRecognitionError):
            await identify_song(b"")

    def test_soundcloud_search_uses_only_uploader_downloadable_tracks(self):
        fake_result = {
            "entries": [
                {
                    "title": "Golden Brown",
                    "uploader": "The Stranglers",
                    "webpage_url": "https://soundcloud.com/artist/golden-brown-stream",
                    "downloadable": False,
                },
                {
                    "title": "Golden Brown",
                    "uploader": "The Stranglers",
                    "webpage_url": "https://soundcloud.com/artist/golden-brown-download",
                    "downloadable": True,
                },
            ]
        }

        class FakeYDL:
            def __init__(self, options):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            def extract_info(self, query, download=False):
                self.query = query
                return fake_result

        with patch("app.services.media_recognition.yt_dlp.YoutubeDL", FakeYDL):
            result = _find_downloadable_soundcloud_url("Golden Brown", "The Stranglers")

        self.assertEqual(
            result,
            "https://soundcloud.com/artist/golden-brown-download",
        )


    def test_soundcloud_search_resolves_missing_downloadable_flag(self):
        flat_result = {
            "entries": [{
                "title": "Golden Brown",
                "uploader": "The Stranglers",
                "webpage_url": "https://soundcloud.com/artist/golden-brown",
            }]
        }
        detail_result = {
            "title": "Golden Brown",
            "uploader": "The Stranglers",
            "webpage_url": "https://soundcloud.com/artist/golden-brown",
            "downloadable": True,
        }

        class FakeYDL:
            def __init__(self, options):
                self.options = options

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            def extract_info(self, query, download=False):
                if str(query).startswith("scsearch"):
                    return flat_result
                return detail_result

        with patch("app.services.media_recognition.yt_dlp.YoutubeDL", FakeYDL):
            result = _find_downloadable_soundcloud_url("Golden Brown", "The Stranglers")

        self.assertEqual(
            result,
            "https://soundcloud.com/artist/golden-brown",
        )

    def test_soundcloud_normalization_preserves_cyrillic_track_names(self):
        self.assertEqual(_normalize("Дикая львица"), "дикая львица")
        self.assertGreater(_similarity("Дикая львица", "ДИКАЯ ЛЬВИЦА (Official Video)"), 0.8)

    def test_soundcloud_search_returns_original_mix_and_remix_versions(self):
        flat_result = {
            "entries": [
                {
                    "title": "Дикая львица (Original)",
                    "uploader": "ALEX & RUS",
                    "webpage_url": "https://soundcloud.com/alexrus/dikaya-original",
                },
                {
                    "title": "Дикая львица (Remix)",
                    "uploader": "DJ Remix",
                    "webpage_url": "https://soundcloud.com/djremix/dikaya-remix",
                },
            ]
        }
        details = {
            "https://soundcloud.com/alexrus/dikaya-original": {
                "title": "Дикая львица (Original)",
                "uploader": "ALEX & RUS",
                "webpage_url": "https://soundcloud.com/alexrus/dikaya-original",
                "downloadable": True,
                "thumbnail": "https://example.org/original.jpg",
            },
            "https://soundcloud.com/djremix/dikaya-remix": {
                "title": "Дикая львица (Remix)",
                "uploader": "DJ Remix",
                "webpage_url": "https://soundcloud.com/djremix/dikaya-remix",
                "downloadable": False,
                "thumbnail": "https://example.org/remix.jpg",
            },
        }

        class FakeYDL:
            def __init__(self, options):
                self.options = options

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            def extract_info(self, query, download=False):
                if self.options.get("extract_flat"):
                    return flat_result
                return details[query]

        with patch("app.services.media_recognition.yt_dlp.YoutubeDL", FakeYDL):
            result = search_soundcloud_versions("Дикая львица", "ALEX & RUS", 6)

        self.assertEqual(len(result), 2)
        self.assertTrue(any(item["downloadable"] for item in result))
        self.assertTrue(any(not item["downloadable"] for item in result))
        self.assertTrue(all(item["artwork"] for item in result))

    def test_extract_audio_sample_returns_in_memory_bytes(self):
        from app.services.media_recognition import extract_audio_sample

        fake_result = type(
            "Completed",
            (),
            {"returncode": 0, "stdout": b"mp3-sample", "stderr": b""},
        )()
        with patch("app.services.media_recognition.shutil.which", return_value="/usr/bin/ffmpeg"), patch(
            "app.services.media_recognition.subprocess.run",
            return_value=fake_result,
        ):
            result = extract_audio_sample(__import__("pathlib").Path("/tmp/test.mp4"))

        self.assertEqual(result, b"mp3-sample")

    def test_soundcloud_search_does_not_return_non_soundcloud_url(self):
        fake_result = {
            "entries": [
                {
                    "title": "Golden Brown",
                    "uploader": "The Stranglers",
                    "webpage_url": "https://example.org/golden-brown",
                    "downloadable": True,
                }
            ]
        }

        class FakeYDL:
            def __init__(self, options):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            def extract_info(self, query, download=False):
                return fake_result

        with patch("app.services.media_recognition.yt_dlp.YoutubeDL", FakeYDL):
            result = _find_downloadable_soundcloud_url("Golden Brown", "The Stranglers")

        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
