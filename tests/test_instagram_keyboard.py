import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramNetworkError

from app.handlers.downloads import (
    HourglassProgress,
    _deliver_instagram,
    _make_youtube_keyboard,
    _media_signature,
    _with_signature,
    _send_telegram_with_retry,
)
from app.services.instagram import InstagramDownloadedMedia, InstagramInfo


class FakeMessage:
    def __init__(self):
        self.photos = []
        self.videos = []
        self.documents = []
        self.followups = []

    async def answer_photo(self, **kwargs):
        self.photos.append(kwargs)

    async def answer_video(self, **kwargs):
        self.videos.append(kwargs)

    async def answer_document(self, **kwargs):
        self.documents.append(kwargs)

    async def answer(self, *args, **kwargs):
        self.followups.append((args, kwargs))


class FakeProgressMessage:
    def __init__(self, text=""):
        self.text = text
        self.deleted = False
        self.replies = []

    async def delete(self):
        self.deleted = True

    async def answer(self, text):
        reply = FakeProgressMessage(text)
        self.replies.append(reply)
        return reply

    async def edit_text(self, text, **kwargs):
        self.text = text
        return self


def make_info(url, title, content_type, media_type):
    return InstagramInfo(
        url=url,
        title=title,
        uploader="test_creator",
        duration=12 if media_type == "video" else None,
        thumbnail=None,
        available_heights=(1080, 720) if media_type == "video" else (),
        item_count=1,
        media_types=(media_type,),
        content_type=content_type,
    )


class InstagramDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_instagram_video_is_sent_without_song_recognition_or_buttons(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            video = root / "001-video.mp4"
            video.write_bytes(b"video-bytes")
            media = InstagramDownloadedMedia(paths=(video,), work_dir=root)
            info = make_info(
                "https://instagram.com/reel/ABC123/",
                "Test Reel",
                "Reel",
                "video",
            )
            message = FakeMessage()

            sent = await _deliver_instagram(
                message,
                media,
                info,
                12345,
                SimpleNamespace(bot_upload_limit_mb=49),
                SimpleNamespace(),
            )

            self.assertEqual(sent, 1)
            self.assertEqual(len(message.videos), 1)
            self.assertNotIn("reply_markup", message.videos[0])
            self.assertEqual(message.followups, [])

    async def test_instagram_photo_is_sent_without_extra_buttons(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            image = root / "001-photo.jpg"
            image.write_bytes(b"image-bytes")
            media = InstagramDownloadedMedia(paths=(image,), work_dir=root)
            info = make_info(
                "https://instagram.com/p/ABC123/",
                "Photo",
                "Post",
                "image",
            )
            message = FakeMessage()

            sent = await _deliver_instagram(
                message,
                media,
                info,
                12345,
                SimpleNamespace(bot_upload_limit_mb=49),
                SimpleNamespace(),
            )

            self.assertEqual(sent, 1)
            self.assertEqual(len(message.photos), 1)
            self.assertNotIn("reply_markup", message.photos[0])
            self.assertEqual(message.followups, [])

    async def test_non_mp4_video_is_sent_as_document_without_song_button(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            video = root / "001-video.mov"
            video.write_bytes(b"video-bytes")
            media = InstagramDownloadedMedia(paths=(video,), work_dir=root)
            info = make_info(
                "https://instagram.com/reel/ABC123/",
                "MOV Reel",
                "Reel",
                "video",
            )
            message = FakeMessage()

            sent = await _deliver_instagram(
                message,
                media,
                info,
                12345,
                SimpleNamespace(bot_upload_limit_mb=49),
                SimpleNamespace(),
            )

            self.assertEqual(sent, 1)
            self.assertEqual(message.videos, [])
            self.assertEqual(len(message.documents), 1)
            self.assertNotIn("reply_markup", message.documents[0])
            self.assertEqual(message.followups, [])

    async def test_webp_image_is_converted_to_large_jpeg_photo(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            image = root / "001-photo.webp"
            Image.new("RGB", (320, 568), "white").save(image, "WEBP")
            media = InstagramDownloadedMedia(paths=(image,), work_dir=root)
            info = make_info(
                "https://instagram.com/stories/example/123456/",
                "Story",
                "Story",
                "image",
            )
            message = FakeMessage()

            sent = await _deliver_instagram(
                message,
                media,
                info,
                12345,
                SimpleNamespace(bot_upload_limit_mb=49, bot_username="@TortibOlBot"),
                SimpleNamespace(),
            )

            self.assertEqual(sent, 1)
            self.assertEqual(len(message.photos), 1)
            self.assertEqual(message.documents, [])
            uploaded_path = message.photos[0]["photo"].path
            self.assertTrue(str(uploaded_path).endswith(".jpg"))
            with Image.open(uploaded_path) as uploaded:
                self.assertEqual(max(uploaded.size), 1080)


class HourglassProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_progress_uses_one_message_and_stops_cleanly(self):
        original = FakeProgressMessage("checking")
        progress = await HourglassProgress.start(original, "Media yuklanmoqda")

        self.assertEqual(original.text, "⏳ Media yuklanmoqda")
        self.assertEqual(original.replies, [])

        await progress.edit_text("Instagram media yuklanmoqda")
        self.assertEqual(original.text, "⏳ Instagram media yuklanmoqda")

        await progress.stop("✅ Tayyor")
        self.assertEqual(original.text, "✅ Tayyor")
        self.assertFalse(original.deleted)


class TelegramUploadRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_retries_once_after_telegram_timeout(self):
        calls = 0

        async def send():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise TelegramNetworkError(method=object(), message="Request timeout error")
            return "sent"

        with patch("app.handlers.downloads.asyncio.sleep", new=AsyncMock()):
            result = await _send_telegram_with_retry(send)

        self.assertEqual(result, "sent")
        self.assertEqual(calls, 2)

    async def test_does_not_retry_more_than_twice(self):
        calls = 0

        async def send():
            nonlocal calls
            calls += 1
            raise TelegramNetworkError(method=object(), message="Request timeout error")

        with patch("app.handlers.downloads.asyncio.sleep", new=AsyncMock()):
            with self.assertRaises(TelegramNetworkError):
                await _send_telegram_with_retry(send)

        self.assertEqual(calls, 2)


class PlatformKeyboardTests(unittest.TestCase):
    def test_youtube_keeps_quality_and_mp3_buttons(self):
        markup = _make_youtube_keyboard("YT123", (1080, 720, 480))
        buttons = [b for row in markup.inline_keyboard for b in row]
        self.assertEqual(
            [b.callback_data for b in buttons],
            [
                "yt:video:YT123:1080",
                "yt:video:YT123:720",
                "yt:video:YT123:480",
                "yt:audio:YT123",
            ],
        )

    def test_media_signature_uses_configured_bot_username(self):
        settings = SimpleNamespace(bot_username="@TortibOl_TestBot")
        self.assertEqual(_media_signature(settings), "👉 @TortibOl_TestBot")
        self.assertIn("👉 @TortibOl_TestBot", _with_signature("My media", settings))


if __name__ == "__main__":
    unittest.main()
