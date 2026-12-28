import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.services.bot_api_delivery import (
    BotAPIDelivery,
    LocalBotAPINotConfigured,
    LocalBotAPIFileTooLarge,
)


class BotAPIDeliveryTests(unittest.IsolatedAsyncioTestCase):
    def make_settings(self, *, api_url="http://127.0.0.1:8081", max_mb=10):
        return SimpleNamespace(
            local_bot_api_url=api_url,
            local_bot_api_max_upload_mb=max_mb,
            local_bot_api_concurrency=2,
        )

    async def test_mp4_is_sent_as_streamable_video(self):
        bot = SimpleNamespace(send_video=AsyncMock())
        delivery = BotAPIDelivery(bot, self.make_settings())
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "clip.mp4"
            path.write_bytes(b"mp4-data")
            await delivery.send_file(123, path, "caption")

        bot.send_video.assert_awaited_once()
        kwargs = bot.send_video.await_args.kwargs
        self.assertEqual(kwargs["chat_id"], 123)
        self.assertTrue(kwargs["supports_streaming"])
        self.assertIsNone(kwargs["parse_mode"])

    async def test_mp3_is_sent_as_audio(self):
        bot = SimpleNamespace(send_audio=AsyncMock())
        delivery = BotAPIDelivery(bot, self.make_settings())
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "track.mp3"
            path.write_bytes(b"audio-data")
            await delivery.send_file(456, path, "audio")

        bot.send_audio.assert_awaited_once()
        self.assertEqual(bot.send_audio.await_args.kwargs["chat_id"], 456)

    async def test_other_file_is_sent_as_document(self):
        bot = SimpleNamespace(send_document=AsyncMock())
        delivery = BotAPIDelivery(bot, self.make_settings())
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "archive.bin"
            path.write_bytes(b"document-data")
            await delivery.send_file(789, path, "file")

        bot.send_document.assert_awaited_once()

    async def test_requires_local_bot_api_url(self):
        delivery = BotAPIDelivery(
            SimpleNamespace(send_document=AsyncMock()),
            self.make_settings(api_url=""),
        )
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "large.bin"
            path.write_bytes(b"x")
            with self.assertRaises(LocalBotAPINotConfigured):
                await delivery.send_file(1, path, "large")

    async def test_rejects_files_above_configured_safe_limit(self):
        delivery = BotAPIDelivery(
            SimpleNamespace(send_document=AsyncMock()),
            self.make_settings(max_mb=1),
        )
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "too-large.bin"
            path.write_bytes(b"x" * (1024 * 1024 + 1))
            with self.assertRaises(LocalBotAPIFileTooLarge):
                await delivery.send_file(1, path, "large")


if __name__ == "__main__":
    unittest.main()
