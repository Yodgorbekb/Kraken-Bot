from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramNetworkError
from aiogram.types import FSInputFile

from app.config import Settings

logger = logging.getLogger(__name__)


class BotAPIDeliveryError(RuntimeError):
    """A media file could not be delivered through Telegram's Bot API."""


class LocalBotAPINotConfigured(BotAPIDeliveryError):
    pass


class LocalBotAPIFileTooLarge(BotAPIDeliveryError):
    pass


class BotAPIDelivery:
    """Send large downloads through the bot itself, without a logged-in user account.

    The Bot instance must use an aiogram session configured for the self-hosted
    Telegram Bot API server (`is_local=True`).
    """

    VIDEO_EXTENSIONS = {".mp4"}
    AUDIO_EXTENSIONS = {".mp3", ".m4a"}

    def __init__(self, bot: Bot, settings: Settings) -> None:
        self.bot = bot
        self.settings = settings
        self._send_semaphore = asyncio.Semaphore(settings.local_bot_api_concurrency)

    @property
    def ready(self) -> bool:
        """True when a Local Bot API URL is configured (connectivity is checked at startup)."""
        return bool(self.settings.local_bot_api_url)

    async def send_file(
        self,
        recipient_id: int,
        file_path: Path,
        caption: str,
    ) -> None:
        if not self.ready:
            raise LocalBotAPINotConfigured(
                "LOCAL_BOT_API_URL sozlanmagan. Katta fayllarni yuborish uchun Local Bot API serverini yoqing."
            )

        path = Path(file_path)
        if not path.is_file():
            raise BotAPIDeliveryError("Yuboriladigan media fayli topilmadi.")

        size_bytes = path.stat().st_size
        max_bytes = self.settings.local_bot_api_max_upload_mb * 1024 * 1024
        if size_bytes > max_bytes:
            raise LocalBotAPIFileTooLarge(
                f"Fayl Local Bot API limitidan katta ({self.settings.local_bot_api_max_upload_mb} MB)."
            )

        suffix = path.suffix.lower()
        upload = FSInputFile(path)
        common = {
            "chat_id": recipient_id,
            "caption": (caption or "")[:900],
            # Captions are plain text here; do not parse user-generated media titles as HTML.
            "parse_mode": None,
        }

        async with self._send_semaphore:
            for attempt in range(2):
                try:
                    if suffix in self.VIDEO_EXTENSIONS:
                        await self.bot.send_video(
                            video=upload,
                            supports_streaming=True,
                            **common,
                        )
                    elif suffix in self.AUDIO_EXTENSIONS:
                        await self.bot.send_audio(audio=upload, **common)
                    else:
                        await self.bot.send_document(document=upload, **common)
                    return
                except TelegramNetworkError as exc:
                    if attempt == 0:
                        logger.warning(
                            "Local Bot API network interruption; retrying upload once: recipient=%s size_mb=%.1f",
                            recipient_id,
                            size_bytes / (1024 * 1024),
                        )
                        await asyncio.sleep(2)
                        continue
                    logger.warning(
                        "Local Bot API upload failed: recipient=%s size_mb=%.1f type=%s",
                        recipient_id,
                        size_bytes / (1024 * 1024),
                        type(exc).__name__,
                    )
                    raise BotAPIDeliveryError(
                        "Telegram Local Bot API orqali media yuborilmadi. Server holati va fayl hajmini tekshiring."
                    ) from exc
                except Exception as exc:
                    logger.warning(
                        "Local Bot API upload failed: recipient=%s size_mb=%.1f type=%s",
                        recipient_id,
                        size_bytes / (1024 * 1024),
                        type(exc).__name__,
                    )
                    raise BotAPIDeliveryError(
                        "Telegram Local Bot API orqali media yuborilmadi. Server holati va fayl hajmini tekshiring."
                    ) from exc
