from __future__ import annotations

import asyncio
import html
import logging
import re
import secrets
import shutil
import time
from contextlib import nullcontext
from dataclasses import dataclass

from aiogram import F, Router
from aiogram.exceptions import TelegramNetworkError, TelegramRetryAfter
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.types import CallbackQuery, FSInputFile, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.config import Settings
from app.database import Database
from app.handlers.facebook import queue_facebook_download
from app.handlers.pinterest import queue_pinterest_download
from app.services.facebook import FacebookInfo, facebook_content_type, is_facebook_url
from app.services.facebook_cookies import FacebookCookieManager
from app.services.pinterest import PinterestInfo, is_pinterest_url, pinterest_content_type
from app.services.download_queue import DownloadJob, DownloadQueue, QueueStoppedError
from app.services.cobalt import CobaltError, download_with_cobalt
from app.services.instagram import (
    InstagramAccessError,
    InstagramCookieExpiredError,
    InstagramDownloadError,
    InstagramDownloadedMedia,
    InstagramInfo,
    VIDEO_EXTENSIONS,
    download_instagram_media,
    instagram_content_type,
    is_instagram_url,
)
from app.services.instagram_cookies import InstagramCookieManager
from app.services.youtube_cookies import YouTubeCookieManager
from app.services.subscription import build_subscription_keyboard, check_user_subscription
from app.services.bot_api_delivery import BotAPIDelivery, BotAPIDeliveryError
import json
import subprocess

from app.services.youtube import (
    CookieRequiredError,
    DownloadLimitExceeded,
    DownloadedMedia,
    FormatUnavailableError,
    LiveStreamError,
    MediaDownloadError,
    VideoInfo,
    download_youtube_audio,
    download_youtube_video,
    inspect_youtube_url,
    is_youtube_url,
)

logger = logging.getLogger(__name__)
VIDEO_ACTION = "video"
AUDIO_ACTION = "audio"


@dataclass(slots=True)
class PendingYouTubeRequest:
    user_id: int
    url: str
    info: VideoInfo
    created_at: float
    processing: bool = False


class HourglassProgress:
    """One Telegram message with a low-frequency hourglass animation."""

    _animating = 0  # hozir nechta animatsiya ishlayapti

    def __init__(self, message: Message, text: str) -> None:
        self.message = message
        self._text = text
        self._task: asyncio.Task | None = None
        self._closed = False
        self._frame = 0
        self._edit_lock = asyncio.Lock()

    @classmethod
    async def start(cls, original: Message, text: str) -> "HourglassProgress":
        progress = cls(original, text)
        try:
            await original.edit_text(f"⏳ {text}")
        except Exception:
            try:
                progress.message = await original.answer(f"⏳ {text}")
            except Exception:
                pass
        progress._task = asyncio.create_task(
            progress._animate(),
            name="hourglass-progress",
        )
        return progress

    async def _safe_edit(self, text: str) -> None:
        async with self._edit_lock:
            try:
                await self.message.edit_text(text)
            except TelegramRetryAfter as exc:
                await asyncio.sleep(min(float(exc.retry_after), 30))
            except Exception as exc:
                # Concurrent updates may make a Telegram edit redundant.
                logger.debug("Progress message edit skipped: %s", type(exc).__name__)

    async def _animate(self) -> None:
        frames = ("⏳", "⌛")
        HourglassProgress._animating += 1
        try:
            while not self._closed:
                # Hammasi birga sekundiga ~1 tadan ko'p tahrir qilmaydi.
                await asyncio.sleep(max(5, HourglassProgress._animating))
                if self._closed:
                    return
                self._frame = 1 - self._frame
                await self._safe_edit(f"{frames[self._frame]} {self._text}")
        finally:
            HourglassProgress._animating -= 1

    async def edit_text(self, text: str, **kwargs):
        self._text = text
        frame = "⏳" if self._frame == 0 else "⌛"
        payload = f"{frame} {text}"
        async with self._edit_lock:
            for attempt in range(2):
                try:
                    return await self.message.edit_text(payload, **kwargs)
                except TelegramRetryAfter as exc:
                    if attempt == 0:
                        await asyncio.sleep(min(float(exc.retry_after), 30))
                        continue
                    logger.debug("Progress edit_text retry-after skipped")
                    return None
                except TelegramNetworkError as exc:
                    if attempt == 0:
                        await asyncio.sleep(1.5)
                        continue
                    logger.debug("Progress edit_text network error skipped: %s", type(exc).__name__)
                    return None
                except Exception as exc:
                    if "message is not modified" in str(exc).lower():
                        return None
                    logger.debug("Progress edit_text skipped: %s", type(exc).__name__)
                    return None

    async def stop(self, final_text: str | None = None, **kwargs):
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if final_text is not None:
            self._text = final_text
            try:
                async with self._edit_lock:
                    return await self.message.edit_text(final_text, **kwargs)
            except Exception:
                return None
        return None

    async def delete(self):
        await self.stop()
        try:
            await self.message.delete()
        except Exception:
            pass


def _media_signature(settings: Settings) -> str:
    username = (getattr(settings, "bot_username", "@TortibOlBot") or "@TortibOlBot").strip()
    if username and not username.startswith("@"):
        username = "@" + username
    return f"👉 {html.escape(username)}"


def _with_signature(caption: str, settings: Settings) -> str:
    signature = _media_signature(settings)
    return f"{caption.rstrip()}\n\n{signature}" if signature else caption


def _prepare_instagram_photo(path: Path, work_dir: Path, index: int) -> Path:
    """Normalize Story photos for Telegram and upscale tiny previews for display."""
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return path

    target = work_dir / f".telegram-photo-{index:03d}.jpg"
    try:
        with Image.open(path) as opened:
            image = ImageOps.exif_transpose(opened)
            if getattr(image, "is_animated", False):
                image.seek(0)
            image = image.copy()
        width, height = image.size
        if width <= 0 or height <= 0:
            return path

        longest = max(width, height)
        target_longest = min(2048, max(1080, longest))
        scale = target_longest / longest
        if scale != 1:
            image = image.resize(
                (max(1, round(width * scale)), max(1, round(height * scale))),
                Image.Resampling.LANCZOS,
            )

        if image.mode in ("RGBA", "LA") or "transparency" in image.info:
            rgba = image.convert("RGBA")
            background = Image.new("RGB", rgba.size, "white")
            background.paste(rgba, mask=rgba.getchannel("A"))
            image = background
        else:
            image = image.convert("RGB")

        quality = 92
        while True:
            image.save(target, format="JPEG", quality=quality, optimize=True, progressive=True)
            if target.stat().st_size <= 9 * 1024 * 1024 or quality <= 78:
                break
            quality -= 4
        return target
    except Exception:
        logger.warning("Instagram photo could not be decoded; sending original.")
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        return path


def _extract_url(text: str) -> str | None:
    match = re.search(r"https?://[^\s<>]+", text or "", re.IGNORECASE)
    return match.group(0).rstrip(".,!?;:)]}") if match else None


def _format_duration(seconds: int | None) -> str:
    if seconds is None:
        return "Noma'lum"
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _make_youtube_keyboard(token: str, heights: tuple[int, ...]):
    builder = InlineKeyboardBuilder()
    for height in heights:
        builder.button(
            text=f"🎬 {height}p",
            callback_data=f"yt:{VIDEO_ACTION}:{token}:{height}",
        )
    builder.adjust(2)
    builder.button(
        text="🎵 Only Audio (MP3)",
        callback_data=f"yt:{AUDIO_ACTION}:{token}",
    )
    builder.adjust(2)
    return builder.as_markup()


def _youtube_caption(info: VideoInfo) -> str:
    return (
        f"<b>{html.escape(info.title[:240])}</b>\n"
        f"👤 {html.escape(info.uploader[:100])}\n"
        f"⏱ {_format_duration(info.duration)}\n\n"
        "Yuklash variantini tanlang:"
    )


def _instagram_caption(info: InstagramInfo) -> str:
    return (
        f"<b>{html.escape(info.title[:220])}</b>\n"
        f"📷 Instagram {html.escape(info.content_type)}\n"
        f"👤 {html.escape(info.uploader[:100])}\n"
        f"📦 Media elementlari: {info.item_count}\n"
        "⏳ Media avtomatik yuklanmoqda..."
    )


def _youtube_cookiefile(manager: YouTubeCookieManager | None):
    return manager.cookiefile() if manager is not None else nullcontext()


def _cleanup(media: DownloadedMedia | InstagramDownloadedMedia | None) -> None:
    if media is not None:
        shutil.rmtree(media.work_dir, ignore_errors=True)


async def _require_subscription(
    message: Message,
    settings: Settings,
    database: Database,
) -> bool:
    if message.from_user is None:
        return False
    if await database.is_admin(message.from_user.id, settings.admin_ids):
        return True
    allowed, missing, config_error = await check_user_subscription(
        message.bot,
        database,
        message.from_user.id,
    )
    if allowed:
        return True
    text = (
        "Obunani tekshirish hozir ishlamayapti. Bot kanalga administrator qilib qo'shilganini tekshiring."
        if config_error
        else (
            "<b>TortibOl Botdan foydalanish uchun kanallarimizga obuna bo'ling.</b>\n"
            "Obuna bo'lgach, «Tekshirish» tugmasini bosing."
        )
    )
    await message.answer(text, reply_markup=build_subscription_keyboard(missing))
    return False


def _prune_pending(pending: dict, *, max_items: int = 300, ttl: int = 1800) -> None:
    now = time.time()
    for key, item in list(pending.items()):
        if now - item.created_at > ttl and not item.processing:
            pending.pop(key, None)
    while len(pending) >= max_items:
        oldest = next(
            (
                (key, item)
                for key, item in sorted(pending.items(), key=lambda pair: pair[1].created_at)
                if not item.processing
            ),
            None,
        )
        if oldest is None:
            break
        pending.pop(oldest[0], None)


def _store_youtube_request(
    pending: dict[str, PendingYouTubeRequest],
    user_id: int,
    url: str,
    info: VideoInfo,
) -> str:
    _prune_pending(pending, max_items=300, ttl=1800)
    now = time.time()
    token = secrets.token_urlsafe(6).replace("-", "").replace("_", "")[:8]
    pending[token] = PendingYouTubeRequest(user_id, url, info, now)
    return token


def _probe_media_metadata(path: Path) -> tuple[int | None, int | None, int | None]:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None, None, None
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_streams",
                "-show_format",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            return None, None, None
        data = json.loads(proc.stdout)
    except Exception:
        return None, None, None

    width = height = duration = None
    for stream in data.get("streams") or []:
        if stream.get("codec_type") == "video":
            w = stream.get("width")
            h = stream.get("height")
            if isinstance(w, int) and w > 0:
                width = w
            if isinstance(h, int) and h > 0:
                height = h
            break

    raw_dur = (data.get("format") or {}).get("duration")
    if raw_dur is not None:
        try:
            duration = max(1, round(float(raw_dur)))
        except (TypeError, ValueError):
            duration = None
    return width, height, duration


def _extract_video_thumbnail(video_path: Path, work_dir: Path) -> Path | None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    thumb_path = work_dir / ".youtube-thumb.jpg"
    try:
        proc = subprocess.run(
            [
                ffmpeg,
                "-y",
                "-ss",
                "00:00:01",
                "-i",
                str(video_path),
                "-frames:v",
                "1",
                "-q:v",
                "3",
                str(thumb_path),
            ],
            capture_output=True,
            timeout=20,
            check=False,
        )
        if proc.returncode == 0 and thumb_path.is_file() and thumb_path.stat().st_size > 0:
            return thumb_path
    except Exception:
        pass
    thumb_path.unlink(missing_ok=True)
    return None


async def _deliver_youtube(
    message: Message,
    media: DownloadedMedia,
    info: VideoInfo,
    kind: str,
    recipient_id: int,
    settings: Settings,
    delivery: BotAPIDelivery,
) -> None:
    size_mb = media.path.stat().st_size / (1024 * 1024)
    title = info.title[:180]
    if size_mb > settings.bot_upload_limit_mb:
        try:
            await _send_telegram_with_retry(
                lambda: delivery.send_file(
                    recipient_id,
                    media.path,
                    _with_signature(title, settings),
                )
            )
            await _send_telegram_with_retry(
                lambda: message.answer("✅ Katta fayl yuborildi.")
            )
            return
        except BotAPIDeliveryError as exc:
            raise MediaDownloadError(
                "Katta fayl yuborish uchun Local Bot API server sozlanmagan yoki fayl limiti oshgan."
            ) from exc

    if kind == AUDIO_ACTION:
        await _send_telegram_with_retry(
            lambda: message.answer_audio(
                audio=FSInputFile(media.path),
                title=title[:64],
                performer=info.uploader[:64],
                caption=_with_signature(f"🎵 {html.escape(title)}", settings),
                request_timeout=300,
            )
        )
    elif media.path.suffix.lower() == ".mp4":
        width, height, duration = await asyncio.to_thread(_probe_media_metadata, media.path)
        thumb_path = await asyncio.to_thread(_extract_video_thumbnail, media.path, media.work_dir)
        thumb_file = FSInputFile(thumb_path) if thumb_path else None
        await _send_telegram_with_retry(
            lambda: message.answer_video(
                video=FSInputFile(media.path),
                caption=_with_signature(f"🎬 {html.escape(title)}", settings),
                width=width,
                height=height,
                duration=duration or info.duration,
                thumbnail=thumb_file,
                supports_streaming=True,
                request_timeout=300,
            )
        )
    else:
        await _send_telegram_with_retry(
            lambda: message.answer_document(
                document=FSInputFile(media.path),
                caption=_with_signature(f"📁 {html.escape(title)}", settings),
                request_timeout=300,
            )
        )


async def _send_telegram_with_retry(send_operation, attempts: int = 2):
    for attempt in range(attempts):
        try:
            return await send_operation()
        except TelegramRetryAfter as exc:
            if attempt + 1 >= attempts:
                raise
            await asyncio.sleep(min(float(exc.retry_after), 30))
        except TelegramNetworkError:
            if attempt + 1 >= attempts:
                raise
            logger.warning(
                "Telegram media upload timed out; retrying attempt %s/%s",
                attempt + 2,
                attempts,
            )
            await asyncio.sleep(3 * (attempt + 1))


async def _deliver_instagram(
    message: Message,
    media: InstagramDownloadedMedia,
    info: InstagramInfo,
    recipient_id: int,
    settings: Settings,
    delivery: BotAPIDelivery,
) -> int:
    """Deliver downloaded Instagram photos/videos without optional song features."""
    sent = 0
    total = len(media.paths)
    title = info.title[:160]

    for index, path in enumerate(media.paths, start=1):
        caption = f"{title} ({index}/{total})"
        extension = path.suffix.lower()
        is_video = extension in VIDEO_EXTENSIONS

        size_mb = path.stat().st_size / (1024 * 1024)
        if size_mb > settings.bot_upload_limit_mb:
            try:
                await delivery.send_file(
                    recipient_id,
                    path,
                    _with_signature(caption, settings),
                )
                sent += 1
                continue
            except BotAPIDeliveryError as exc:
                raise InstagramDownloadError(
                    "Katta Instagram faylini yuborish uchun Local Bot API server sozlanmagan "
                    "yoki fayl hajmi belgilangan limitdan oshgan."
                ) from exc

        if extension in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
            photo_path = await asyncio.to_thread(
                _prepare_instagram_photo,
                path,
                media.work_dir,
                index,
            )
            photo_size = photo_path.stat().st_size / (1024 * 1024)
            if photo_size <= 9:
                await _send_telegram_with_retry(
                    lambda: message.answer_photo(
                        photo=FSInputFile(photo_path),
                        caption=_with_signature(f"📸 {html.escape(caption)}", settings),
                        request_timeout=180,
                    )
                )
            else:
                await _send_telegram_with_retry(
                    lambda: message.answer_document(
                        document=FSInputFile(photo_path),
                        caption=_with_signature(f"📸 {html.escape(caption)}", settings),
                        request_timeout=300,
                    )
                )
        elif is_video and extension == ".mp4":
            await _send_telegram_with_retry(
                lambda: message.answer_video(
                    video=FSInputFile(path),
                    caption=_with_signature(f"🎬 {html.escape(caption)}", settings),
                    supports_streaming=True,
                    request_timeout=300,
                )
            )
        else:
            await _send_telegram_with_retry(
                lambda: message.answer_document(
                    document=FSInputFile(path),
                    caption=_with_signature(f"📁 {html.escape(caption)}", settings),
                    request_timeout=300,
                )
            )
        sent += 1

    return sent


def register_handlers(
    settings: Settings,
    delivery: BotAPIDelivery,
    download_queue: DownloadQueue,
    database: Database,
    instagram_cookies: InstagramCookieManager | None = None,
    facebook_cookies: FacebookCookieManager | None = None,
    youtube_cookies: YouTubeCookieManager | None = None,
) -> Router:
    router = Router(name="downloads")
    pending_youtube: dict[str, PendingYouTubeRequest] = {}
    metadata_semaphore = asyncio.Semaphore(settings.metadata_workers)

    async def queue_instagram_download(
        source_message: Message,
        status: Message | HourglassProgress,
        url: str,
        info: InstagramInfo,
    ) -> None:
        if not isinstance(status, HourglassProgress):
            status = await HourglassProgress.start(
                status,
                "Instagram media avtomatik yuklanmoqda...",
            )
        user_id = source_message.from_user.id
        db_id = await database.start_download(user_id, "instagram", "media")

        async def on_error(error_message: str) -> None:
            await database.finish_download(db_id, "failed", error_message)
            try:
                await status.stop(error_message)
            except Exception:
                logger.exception("Could not update Instagram queue error status")

        async def run() -> None:
            media: InstagramDownloadedMedia | None = None
            cookie_text: str | None = None
            cookie_version: str | None = None
            used_cookie_for_download = False
            try:
                await database.finish_download(db_id, "running")
                await status.edit_text("Instagram media yuklanmoqda...")
                media = None
                cobalt_url = await database.get_setting(
                    "cobalt_api_url",
                    settings.cobalt_api_url,
                )
                if cobalt_url:
                    try:
                        media = await download_with_cobalt(
                            url,
                            cobalt_url,
                            settings.download_dir,
                            settings.max_download_mb,
                            settings.cobalt_api_key,
                        )
                    except CobaltError as exc:
                        logger.warning(
                            "Cobalt fallback unavailable; trying Instagram extractors: %s",
                            str(exc)[:220],
                        )

                if media is None:
                    if instagram_cookies is not None:
                        bundle = await instagram_cookies.prepare_for_download()
                        cookie_text = bundle.cookie_text
                        cookie_version = bundle.cookie_version
                        if bundle.expired_now and cookie_version:
                            await instagram_cookies.notify_admins_expired(
                                source_message.bot,
                                cookie_version=cookie_version,
                                status=bundle.status,
                                error_message=bundle.expired_reason or "Instagram cookie muddati tugagan.",
                            )
                    used_cookie_for_download = bool(cookie_text)
                    media = await asyncio.to_thread(
                        download_instagram_media,
                        url,
                        None,
                        settings.download_dir,
                        settings.max_download_mb,
                        cookie_text,
                    )
                await status.edit_text(
                    f"📤 {len(media.paths)} ta media Telegram'ga yuborilmoqda..."
                )
                sent = await _deliver_instagram(
                    source_message,
                    media,
                    info,
                    user_id,
                    settings,
                    delivery,
                )
                if sent == 0:
                    raise InstagramDownloadError("Instagram postidan yuboriladigan media topilmadi.")
                if used_cookie_for_download and instagram_cookies is not None:
                    await instagram_cookies.record_download_success(cookie_version)
                await database.finish_download(db_id, "success")
                if media.warning:
                    await status.stop("⚠️ " + media.warning)
                    return
                try:
                    await status.delete()
                except Exception:
                    pass
            except InstagramCookieExpiredError as exc:
                if instagram_cookies is not None and cookie_version:
                    await instagram_cookies.mark_and_notify_invalid(
                        source_message.bot,
                        cookie_version=cookie_version,
                        status=exc.reason,
                        error_message=str(exc),
                    )
                await database.finish_download(db_id, "failed", str(exc))
                is_admin_user = await database.is_admin(user_id, settings.admin_ids)
                public_msg = (
                    f"{exc} Admin paneldan yangi cookie.txt yuklang."
                    if is_admin_user
                    else "Instagram mediasini hozircha yuklab bo'lmadi. Keyinroq qayta urinib ko'ring."
                )
                await status.stop(public_msg)
            except InstagramAccessError as exc:
                if used_cookie_for_download and instagram_cookies is not None and cookie_version:
                    check_meta = await instagram_cookies.check_live(respect_throttle=True)
                    if check_meta.get("status") in {"expired", "challenge", "decrypt_error"}:
                        err_text = str(check_meta.get("last_error") or "Instagram cookie eskirgan.")
                        await instagram_cookies.notify_admins_expired(
                            source_message.bot,
                            cookie_version=cookie_version,
                            status=str(check_meta["status"]),
                            error_message=err_text,
                        )
                        await database.finish_download(db_id, "failed", err_text)
                        is_admin_user = await database.is_admin(user_id, settings.admin_ids)
                        public_msg = (
                            f"{err_text} Admin paneldan yangi cookie.txt yuklang."
                            if is_admin_user
                            else "Instagram mediasini hozircha yuklab bo'lmadi. Keyinroq qayta urinib ko'ring."
                        )
                        await status.stop(public_msg)
                        return
                await database.finish_download(db_id, "failed", str(exc))
                if not used_cookie_for_download and info.content_type in {"Story", "Highlight"}:
                    await status.stop(
                        "Story yuklash uchun Instagram cookie kerak, hozir faol cookie yo'q. "
                        "Admin paneldan cookie.txt ni yangilang."
                    )
                    return
                await status.stop(str(exc))
            except InstagramDownloadError as exc:
                await database.finish_download(db_id, "failed", str(exc))
                await status.stop(str(exc))
            except Exception as exc:
                logger.exception("Instagram download/delivery failed")
                await database.finish_download(db_id, "failed", str(exc))
                try:
                    await status.stop("Instagram media yuklashda xatolik yuz berdi.")
                except Exception:
                    pass
            finally:
                cookie_text = None
                # Delete the exact download work directory after delivery.
                _cleanup(media)

        try:
            download_queue.enqueue(
                DownloadJob(
                    job_id=f"instagram:auto:{user_id}:{source_message.message_id}",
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
            return

    @router.message(CommandStart())
    async def start(message: Message) -> None:
        if not message.from_user:
            return

        user = message.from_user
        await database.record_user(user.id, user.username, user.first_name)
        saved_language = await database.get_setting(f"lang:{user.id}", "")
        has_language = saved_language in {"uz", "ru", "en"}
        if not has_language:
            # Save English as the default on first start. The user can still
            # choose another language below or later with /lang.
            await database.set_setting(f"lang:{user.id}", "en")

        welcome = (
            "<b>TortibOl Bot</b> ga xush kelibsiz!\n\n"
            "YouTube, Instagram, Facebook yoki Pinterest media havolasini yuboring.\n"
            "Tilni o'zgartirish: /lang"
        )
        if not has_language:
            builder = InlineKeyboardBuilder()
            builder.button(text="🇺🇿 O'zbekcha", callback_data="lang:uz")
            builder.button(text="🇷🇺 Русский", callback_data="lang:ru")
            builder.button(text="🇬🇧 English", callback_data="lang:en")
            builder.adjust(1)
            await message.answer(
                welcome + "\n\nTilni tanlang (ixtiyoriy). Tanlamasangiz, standart til English bo'ladi.",
                reply_markup=builder.as_markup(),
            )
            # Keep the existing mandatory-subscription gate active.
            await _require_subscription(message, settings, database)
            return

        if not await _require_subscription(message, settings, database):
            return
        await message.answer(welcome)

    @router.message(Command("help"))
    async def help_command(message: Message) -> None:
        if not await _require_subscription(message, settings, database):
            return
        await message.answer(
            "YouTube havolasida sifat tanlaysiz. Instagram, Facebook va Pinterest "
            "media avtomatik yuklanadi. Til: /lang"
        )

    @router.message(StateFilter(None), F.text & ~F.text.startswith("/"))
    async def handle_text(message: Message) -> None:
        if not message.from_user or not await _require_subscription(message, settings, database):
            return
        await database.record_user(
            message.from_user.id,
            message.from_user.username,
            message.from_user.first_name,
        )
        url = _extract_url(message.text or "")
        if not url:
            await message.answer("YouTube, Instagram, Facebook yoki Pinterest havolasini yuboring.")
            return

        status_message = await message.answer("⏳")
        status = await HourglassProgress.start(
            status_message,
            "Havola tekshirilmoqda...",
        )
        await metadata_semaphore.acquire()
        try:
            if is_youtube_url(url):
                async with _youtube_cookiefile(youtube_cookies) as yt_cookie:
                    info = await asyncio.to_thread(
                        inspect_youtube_url,
                        url,
                        settings.max_duration_minutes,
                        yt_cookie,
                    )
                token = _store_youtube_request(
                    pending_youtube,
                    message.from_user.id,
                    url,
                    info,
                )
                keyboard = _make_youtube_keyboard(token, info.available_heights)
                caption = _youtube_caption(info)
                thumbnail = info.thumbnail

            elif is_instagram_url(url):
                # Skip yt-dlp metadata inspection for Instagram image carousels.
                # gallery-dl extracts photos and videos directly in the worker.
                content_type = instagram_content_type(url)
                info = InstagramInfo(
                    url=url, title=f"Instagram {content_type}", uploader="Instagram",
                    duration=None, thumbnail=None, available_heights=(),
                    item_count=1, media_types=("unknown",), content_type=content_type,
                )
                await queue_instagram_download(message, status, url, info)
                return

            elif is_facebook_url(url):
                content_type = facebook_content_type(url)
                fb_info = FacebookInfo(
                    url=url,
                    title=f"Facebook {content_type}",
                    uploader="Facebook",
                    duration=None,
                    thumbnail=None,
                    content_type=content_type,
                )
                await queue_facebook_download(
                    message,
                    status,
                    url,
                    fb_info,
                    settings=settings,
                    delivery=delivery,
                    download_queue=download_queue,
                    database=database,
                    cookies=facebook_cookies,
                )
                return

            elif is_pinterest_url(url):
                content_type = pinterest_content_type(url)
                pin_info = PinterestInfo(
                    url=url,
                    title=f"Pinterest {content_type}",
                    uploader="Pinterest",
                    duration=None,
                    thumbnail=None,
                    content_type=content_type,
                )
                await queue_pinterest_download(
                    message,
                    status,
                    url,
                    pin_info,
                    settings=settings,
                    delivery=delivery,
                    download_queue=download_queue,
                    database=database,
                )
                return

            else:
                await status.stop("Bu platforma hozircha qo'llab-quvvatlanmaydi.")
                return
        except (MediaDownloadError, InstagramDownloadError) as exc:
            await status.stop(str(exc))
            return
        except Exception:
            logger.exception("Media metadata extraction failed")
            await status.stop(
                "Havolani tekshirishda xatolik yuz berdi. Keyinroq qayta urinib ko'ring."
            )
            return
        finally:
            metadata_semaphore.release()

        try:
            if thumbnail:
                await message.answer_photo(
                    photo=thumbnail,
                    caption=caption,
                    reply_markup=keyboard,
                )
                await status.delete()
            else:
                await status.stop(caption, reply_markup=keyboard)
        except Exception:
            logger.exception("Could not send media thumbnail")
            await status.stop(caption, reply_markup=keyboard)

    @router.callback_query(F.data == "sub:check")
    async def recheck_subscription(callback: CallbackQuery) -> None:
        allowed, missing, _ = await check_user_subscription(
            callback.bot,
            database,
            callback.from_user.id,
        )
        if allowed or await database.is_admin(callback.from_user.id, settings.admin_ids):
            await callback.answer("✅ Obuna tasdiqlandi.")
            if callback.message:
                await callback.message.answer(
                    "Rahmat! Endi media havolasini yuborishingiz mumkin."
                )
            return
        await callback.answer("Obuna tasdiqlanmadi yoki tekshiruv ishlamayapti.", show_alert=True)
        if callback.message:
            await callback.message.answer(
                "Obuna holati tasdiqlanmadi.",
                reply_markup=build_subscription_keyboard(missing),
            )

    async def check_callback_subscription(callback: CallbackQuery) -> bool:
        allowed, missing, _ = await check_user_subscription(
            callback.bot,
            database,
            callback.from_user.id,
        )
        if not allowed and not await database.is_admin(callback.from_user.id, settings.admin_ids):
            await callback.answer("Avval majburiy obunani bajaring.", show_alert=True)
            if callback.message:
                await callback.message.answer(
                    "Obuna talab qilinadi.",
                    reply_markup=build_subscription_keyboard(missing),
                )
            return False
        return True

    @router.callback_query(F.data.startswith("yt:"))
    async def handle_youtube_choice(callback: CallbackQuery) -> None:
        if not await check_callback_subscription(callback):
            return
        parts = (callback.data or "").split(":")
        if len(parts) < 3:
            await callback.answer("So'rov noto'g'ri.", show_alert=True)
            return
        kind, token = parts[1], parts[2]
        request = pending_youtube.get(token)
        if request is None or time.time() - request.created_at > 1800:
            pending_youtube.pop(token, None)
            await callback.answer("Tanlov eskirgan. Havolani qayta yuboring.", show_alert=True)
            return
        if callback.from_user.id != request.user_id or callback.message is None:
            await callback.answer("Bu tugma siz uchun emas.", show_alert=True)
            return
        if request.processing:
            await callback.answer("Bu yuklash allaqachon navbatda.", show_alert=True)
            return

        if kind == VIDEO_ACTION and len(parts) == 4 and parts[3].isdigit():
            height = int(parts[3])
            if height not in request.info.available_heights:
                await callback.answer("Bu sifat mavjud emas.", show_alert=True)
                return
        elif kind == AUDIO_ACTION and len(parts) == 3:
            height = None
        else:
            await callback.answer("Yuklash varianti noto'g'ri.", show_alert=True)
            return

        request.processing = True
        target = callback.message
        status_message = await target.answer("⏳")
        status = await HourglassProgress.start(
            status_message,
            "YouTube media yuklanmoqda...",
        )
        db_id = await database.start_download(
            request.user_id,
            "youtube",
            "audio" if kind == AUDIO_ACTION else "video",
        )

        async def on_error(error_message: str) -> None:
            request.processing = False
            await database.finish_download(db_id, "failed", error_message)
            await status.stop(error_message)

        async def run() -> None:
            media: DownloadedMedia | None = None
            try:
                await database.finish_download(db_id, "running")
                await status.edit_text("YouTube media yuklanmoqda...")
                async with _youtube_cookiefile(youtube_cookies) as yt_cookie:
                    if kind == VIDEO_ACTION:
                        media = await asyncio.to_thread(
                            download_youtube_video,
                            request.url,
                            height,
                            settings.download_dir,
                            settings.max_download_mb,
                            yt_cookie,
                        )
                    else:
                        media = await asyncio.to_thread(
                            download_youtube_audio,
                            request.url,
                            settings.download_dir,
                            settings.max_download_mb,
                            yt_cookie,
                        )
                await status.edit_text("Telegram'ga yuborilmoqda...")
                await _deliver_youtube(
                    target,
                    media,
                    request.info,
                    kind,
                    request.user_id,
                    settings,
                    delivery,
                )
                await database.finish_download(db_id, "success")
                await status.delete()
            except (DownloadLimitExceeded, MediaDownloadError) as exc:
                await database.finish_download(db_id, "failed", str(exc))
                await status.stop(str(exc))
            except Exception as exc:
                logger.exception("YouTube delivery failed")
                await database.finish_download(db_id, "failed", str(exc))
                try:
                    await status.stop("Yuklashda xatolik yuz berdi.")
                except Exception:
                    pass
            finally:
                _cleanup(media)
                request.processing = False

        try:
            await callback.answer("Navbatga qo'shildi.")
        except Exception:
            pass
        try:
            download_queue.enqueue(
                DownloadJob(
                    job_id=f"youtube:{token}:{kind}:{height or 'audio'}",
                    user_id=request.user_id,
                    runner=run,
                    on_error=on_error,
                    reserved_bytes=min(settings.max_download_mb, 300) * 1024 * 1024,
                )
            )
        except QueueStoppedError as exc:
            request.processing = False
            await database.finish_download(db_id, "failed", str(exc))
            await status.stop(str(exc))
            return

    return router
