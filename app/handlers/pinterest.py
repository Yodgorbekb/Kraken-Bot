from __future__ import annotations

import asyncio
import html
import logging
import shutil

from aiogram import Router
from aiogram.types import FSInputFile, Message

from app.config import Settings
from app.database import Database
from app.services.cobalt import CobaltError, download_with_cobalt
from app.services.download_queue import DownloadJob, DownloadQueue, QueueStoppedError
from app.services.pinterest import (
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    PinterestDownloadedMedia,
    PinterestDownloadError,
    PinterestInfo,
    download_pinterest_media,
)
from app.services.userbot_delivery import RecipientNotKnown, UserbotDelivery, UserbotNotReady

logger = logging.getLogger(__name__)


def _media_signature(settings: Settings) -> str:
    username = (getattr(settings, "bot_username", "@TortibOlBot") or "@TortibOlBot").strip()
    if username and not username.startswith("@"):
        username = "@" + username
    return f"👉 {html.escape(username)}"


def _with_signature(caption: str, settings: Settings) -> str:
    signature = _media_signature(settings)
    return f"{caption.rstrip()}\n\n{signature}" if signature else caption


def _cleanup(media: PinterestDownloadedMedia | None) -> None:
    if media is not None:
        shutil.rmtree(media.work_dir, ignore_errors=True)


async def _deliver_pinterest(
    message: Message,
    media: PinterestDownloadedMedia,
    info: PinterestInfo,
    recipient_id: int,
    settings: Settings,
    userbot: UserbotDelivery,
) -> int:
    sent = 0
    total = len(media.paths)
    title = info.title[:160]

    for index, path in enumerate(media.paths, start=1):
        caption = f"{title} ({index}/{total})" if total > 1 else title
        ext = path.suffix.lower()
        size_mb = path.stat().st_size / (1024 * 1024)

        if size_mb > settings.bot_upload_limit_mb:
            try:
                await userbot.send_file(
                    recipient_id,
                    path,
                    _with_signature(caption, settings),
                )
                sent += 1
                continue
            except (RecipientNotKnown, UserbotNotReady) as exc:
                raise PinterestDownloadError(
                    "Katta Pinterest faylini yuborish uchun Userbot akkaunti tayyor emas "
                    "yoki foydalanuvchi yordamchi akkaunt bilan suhbatni boshlamagan."
                ) from exc

        if ext in IMAGE_EXTENSIONS and size_mb <= 9:
            await message.answer_photo(
                photo=FSInputFile(path),
                caption=_with_signature(f"📌 {html.escape(caption)}", settings),
                request_timeout=180,
            )
        elif ext in VIDEO_EXTENSIONS and ext == ".mp4":
            await message.answer_video(
                video=FSInputFile(path),
                caption=_with_signature(f"📌 {html.escape(caption)}", settings),
                supports_streaming=True,
                request_timeout=300,
            )
        else:
            await message.answer_document(
                document=FSInputFile(path),
                caption=_with_signature(f"📌 {html.escape(caption)}", settings),
                request_timeout=300,
            )
        sent += 1

    return sent


async def queue_pinterest_download(
    source_message: Message,
    status,
    url: str,
    info: PinterestInfo,
    *,
    settings: Settings,
    userbot: UserbotDelivery,
    download_queue: DownloadQueue,
    database: Database,
) -> None:
    if source_message.from_user is None:
        return
    user_id = source_message.from_user.id
    db_id = await database.start_download(user_id, "pinterest", "media")

    async def on_error(error_message: str) -> None:
        await database.finish_download(db_id, "failed", error_message)
        try:
            await status.stop(error_message)
        except Exception:
            logger.exception("Could not update Pinterest queue error status")

    async def run() -> None:
        media = None
        try:
            await database.finish_download(db_id, "running")
            await status.edit_text("Pinterest media yuklanmoqda...")

            cobalt_url = await database.get_setting(
                "cobalt_api_url",
                settings.cobalt_api_url,
            )
            if cobalt_url:
                try:
                    cobalt_media = await download_with_cobalt(
                        url,
                        cobalt_url,
                        settings.download_dir,
                        settings.max_download_mb,
                        settings.cobalt_api_key,
                    )
                    media = PinterestDownloadedMedia(
                        paths=cobalt_media.paths,
                        work_dir=cobalt_media.work_dir,
                        warning=cobalt_media.warning,
                    )
                except CobaltError as exc:
                    logger.warning(
                        "Cobalt Pinterest fallback failed; trying direct extractors: %s",
                        str(exc)[:200],
                    )

            if media is None:
                media = await asyncio.to_thread(
                    download_pinterest_media,
                    url,
                    settings.download_dir,
                    settings.max_download_mb,
                )

            await status.edit_text(
                f"📤 {len(media.paths)} ta Pinterest media Telegram'ga yuborilmoqda..."
            )
            sent = await _deliver_pinterest(
                source_message,
                media,
                info,
                user_id,
                settings,
                userbot,
            )
            if sent == 0:
                raise PinterestDownloadError("Pinterest havolasidan yuboriladigan media topilmadi.")
            await database.finish_download(db_id, "success")
            try:
                await status.delete()
            except Exception:
                pass
        except PinterestDownloadError as exc:
            await database.finish_download(db_id, "failed", str(exc))
            await status.stop(str(exc))
        except Exception as exc:
            logger.exception("Pinterest download/delivery failed")
            await database.finish_download(db_id, "failed", str(exc))
            try:
                await status.stop("Pinterest mediasini yuklashda xatolik yuz berdi.")
            except Exception:
                pass
        finally:
            _cleanup(media)

    try:
        download_queue.enqueue(
            DownloadJob(
                job_id=f"pinterest:auto:{user_id}:{source_message.message_id}",
                source=source_message.model_dump_json(exclude_none=True, exclude_defaults=True),
                user_id=user_id,
                runner=run,
                on_error=on_error,
                reserved_bytes=min(settings.max_download_mb, 160) * 1024 * 1024,
            )
        )
    except QueueStoppedError as exc:
        await database.finish_download(db_id, "failed", str(exc))
        await status.stop(str(exc))


def register_pinterest_router(
    settings: Settings,
    userbot: UserbotDelivery,
    download_queue: DownloadQueue,
    database: Database,
) -> Router:
    return Router(name="pinterest")
