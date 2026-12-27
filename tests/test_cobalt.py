import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.services.cobalt import (
    CobaltError,
    _safe_download_url,
    _validate_instance_url,
    download_with_cobalt,
)


class FakeContent:
    def __init__(self, data: bytes):
        self.data = data

    async def iter_chunked(self, size):
        for index in range(0, len(self.data), size):
            yield self.data[index:index + size]


class FakeResponse:
    def __init__(self, payload=None, data=b"cobalt-media", status=200):
        self.payload = payload or {}
        self.data = data
        self.status = status
        self.headers = {"Content-Length": str(len(data))}
        self.content = FakeContent(data)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def json(self, **kwargs):
        return self.payload


class FakeSession:
    def __init__(self, payload):
        self.payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    def post(self, *args, **kwargs):
        return FakeResponse(payload=self.payload)

    def get(self, *args, **kwargs):
        return FakeResponse(data=b"downloaded-public-media")


class CobaltTests(unittest.IsolatedAsyncioTestCase):
    def test_instance_url_validation(self):
        self.assertEqual(
            _validate_instance_url("https://cobalt.example.com/"),
            "https://cobalt.example.com",
        )
        with self.assertRaises(CobaltError):
            _validate_instance_url("file:///etc/passwd")
        with self.assertRaises(CobaltError):
            _validate_instance_url("https://user:password@cobalt.example.com")

    def test_media_url_requires_https_except_same_cobalt_host(self):
        self.assertTrue(_safe_download_url("https://cdn.example/media.mp4", "cobalt.example"))
        self.assertFalse(_safe_download_url("http://cdn.example/media.mp4", "cobalt.example"))
        self.assertTrue(_safe_download_url("http://cobalt.example/tunnel/123", "cobalt.example"))
        self.assertFalse(_safe_download_url("http://127.0.0.1/private", "cobalt.example"))
        self.assertFalse(_safe_download_url("file:///etc/passwd", "cobalt.example"))

    async def test_cobalt_video_download_response(self):
        payload = {
            "status": "tunnel",
            "url": "https://cdn.example/media.mp4",
            "filename": "public-video.mp4",
        }
        with tempfile.TemporaryDirectory() as temp, patch(
            "app.services.cobalt.aiohttp.ClientSession",
            return_value=FakeSession(payload),
        ):
            result = await download_with_cobalt(
                "https://www.instagram.com/reel/ABC123/",
                "https://cobalt.example.com",
                Path(temp),
                50,
            )
            self.assertEqual(len(result.paths), 1)
            self.assertEqual(result.paths[0].suffix, ".mp4")
            self.assertEqual(result.paths[0].read_bytes(), b"downloaded-public-media")

    async def test_cobalt_picker_downloads_photo_and_video_items_in_order(self):
        payload = {
            "status": "picker",
            "picker": [
                {"type": "photo", "url": "https://cdn.example/1.jpg"},
                {"type": "video", "url": "https://cdn.example/2.mp4"},
            ],
        }
        with tempfile.TemporaryDirectory() as temp, patch(
            "app.services.cobalt.aiohttp.ClientSession",
            return_value=FakeSession(payload),
        ):
            result = await download_with_cobalt(
                "https://www.instagram.com/p/ABC123/",
                "https://cobalt.example.com",
                Path(temp),
                50,
            )
            self.assertEqual([p.suffix for p in result.paths], [".jpg", ".mp4"])
            self.assertEqual([p.name for p in result.paths], ["001.jpg", "002.mp4"])


if __name__ == "__main__":
    unittest.main()
