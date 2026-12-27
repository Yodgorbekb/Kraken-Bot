from __future__ import annotations

import asyncio
import html
import io
import logging
import shutil
from pathlib import Path

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, FSInputFile, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.config import Settings
from app.database import Database
from app.services.cobalt import CobaltError, download_with_cobalt
from app.services.download_queue import DownloadJob, DownloadQueue, QueueStoppedError
from app.services.facebook import (
    FacebookDownloadedMedia,
    FacebookDownloadError,
    FacebookInfo,
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    download_facebook_media,
)
from app.services.facebook_cookies import (
    MAX_COOKIE_BYTES,
    FacebookCookieError,
    FacebookCookieManager,
    render_facebook_status_html,
)
from app.services.userbot_delivery import RecipientNotKnown, UserbotDelivery, UserbotNotReady

logger = logging.getLogger(__name__)


class FacebookFlow(StatesGroup):
    cookie = State()


def _media_signature(settings: Settings) -> str:
    username = (getattr(settings, "bot_username", "@TortibOlBot") or "@TortibOlBot").strip()
    if username and not username.startswith("@"):
        username = "@" + username
    return f"👉 {html.escape(username)}"


def _with_signature(caption: str, settings: Settings) -> str:
    signature = _media_signature(settings)
    return f"{caption.rstrip()}\n\n{signature}" if signature else caption


def _cleanup(media: FacebookDownloadedMedia | None) -> None:
    if media is not None:
        shutil.rmtree(media.work_dir, ignore_errors=True)


async def _deliver_facebook(
    message: Message,
    media: FacebookDownloadedMedia,
    info: FacebookInfo,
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
                raise FacebookDownloadError(
                    "Katta Facebook faylini yuborish uchun Userbot akkaunti tayyor emas "
                    "yoki foydalanuvchi yordamchi akkaunt bilan suhbatni boshlamagan."
                ) from exc

        if ext in IMAGE_EXTENSIONS and size_mb <= 9:
            await message.answer_photo(
                photo=FSInputFile(path),
                caption=_with_signature(f"📘 {html.escape(caption)}", settings),
                request_timeout=180,
            )
        elif ext in VIDEO_EXTENSIONS and ext == ".mp4":
            await message.answer_video(
                video=FSInputFile(path),
                caption=_with_signature(f"📘 {html.escape(caption)}", settings),
                supports_streaming=True,
                request_timeout=300,
            )
        else:
            await message.answer_document(
                document=FSInputFile(path),
                caption=_with_signature(f"📘 {html.escape(caption)}", settings),
                request_timeout=300,
            )
        sent += 1

    return sent


async def queue_facebook_download(
    source_message: Message,
    status,
    url: str,
    info: FacebookInfo,
    *,
    settings: Settings,
    userbot: UserbotDelivery,
    download_queue: DownloadQueue,
    database: Database,
    cookies: FacebookCookieManager | None = None,
) -> None:
    if source_message.from_user is None:
        return
    user_id = source_message.from_user.id
    db_id = await database.start_download(user_id, "facebook", "media")

    async def on_error(error_message: str) -> None:
        await database.finish_download(db_id, "failed", error_message)
        try:
            await status.stop(error_message)
        except Exception:
            logger.exception("Could not update Facebook queue error status")

    async def run() -> None:
        media = None
        try:
            await database.finish_download(db_id, "running")
            await status.edit_text("Facebook media yuklanmoqda...")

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
                    media = FacebookDownloadedMedia(
                        paths=cobalt_media.paths,
                        work_dir=cobalt_media.work_dir,
                        warning=cobalt_media.warning,
                    )
                except CobaltError as exc:
                    logger.warning(
                        "Cobalt Facebook fallback failed; trying direct extractors: %s",
                        str(exc)[:200],
                    )

            used_version = None
            if media is None:
                bundle = await cookies.prepare_for_download() if cookies else None
                cookie_text = bundle.cookie_text if bundle else None
                # Video/Reel: avval cookiesiz (akkaunt kamroq ishlatiladi).
                # Story va postlar login talab qiladi: cookie bo'lsa, darhol shu bilan.
                options = [None, cookie_text] if cookie_text else [None]
                if cookie_text and info.content_type in {"Story", "Post", "Photo"}:
                    options = [cookie_text, None]
                errors: list[FacebookDownloadError] = []
                for option in options:
                    try:
                        media = await asyncio.to_thread(
                            download_facebook_media,
                            url,
                            settings.download_dir,
                            settings.max_download_mb,
                            option,
                        )
                        used_version = bundle.version if option else None
                        break
                    except FacebookDownloadError as exc:
                        errors.append(exc)
                        if option:
                            # Sessiya aybdormi yoki post yopiqmi — jonli tekshiruv aniqlaydi.
                            await cookies.check_live()
                if cookies:
                    await cookies.notify_if_invalid(source_message.bot)
                if media is None:
                    raise errors[-1]

            await status.edit_text(
                f"📤 {len(media.paths)} ta Facebook media Telegram'ga yuborilmoqda..."
            )
            sent = await _deliver_facebook(
                source_message,
                media,
                info,
                user_id,
                settings,
                userbot,
            )
            if sent == 0:
                raise FacebookDownloadError("Facebook havolasidan yuboriladigan media topilmadi.")
            if cookies:
                await cookies.mark_success(used_version)
            await database.finish_download(db_id, "success")
            if media.warning:
                await status.stop("⚠️ " + media.warning)
                return
            try:
                await status.delete()
            except Exception:
                pass
        except FacebookDownloadError as exc:
            await database.finish_download(db_id, "failed", str(exc))
            await status.stop(str(exc))
        except Exception as exc:
            logger.exception("Facebook download/delivery failed")
            await database.finish_download(db_id, "failed", str(exc))
            try:
                await status.stop("Facebook mediasini yuklashda xatolik yuz berdi.")
            except Exception:
                pass
        finally:
            _cleanup(media)

    try:
        download_queue.enqueue(
            DownloadJob(
                job_id=f"facebook:auto:{user_id}:{source_message.message_id}",
                source=source_message.model_dump_json(exclude_none=True, exclude_defaults=True),
                user_id=user_id,
                runner=run,
                on_error=on_error,
                reserved_bytes=min(settings.max_download_mb, 200) * 1024 * 1024,
            )
        )
    except QueueStoppedError as exc:
        await database.finish_download(db_id, "failed", str(exc))
        await status.stop(str(exc))


def register_facebook_router(
    settings: Settings,
    database: Database,
    cookies: FacebookCookieManager,
) -> Router:
    """Admin paneldagi Facebook cookie bo'limi."""
    router = Router(name="facebook")

    async def allowed(user_id: int) -> bool:
        return await database.is_admin(user_id, settings.admin_ids)

    async def delete_quietly(message: Message) -> None:
        try:
            await message.delete()
        except Exception:
            logger.warning("Could not delete the uploaded Facebook cookie message.")

    def keyboard(has_cookie: bool):
        builder = InlineKeyboardBuilder()
        builder.button(
            text="♻️ Cookie almashtirish" if has_cookie else "📤 cookie.txt yuklash",
            callback_data="adm:fb_upload",
        )
        if has_cookie:
            builder.button(text="🧪 Statusni tekshirish", callback_data="adm:fb_check")
            builder.button(text="🗑 Cookie o'chirish", callback_data="adm:fb_delete")
        builder.button(text="⬅️ Asosiy menyu", callback_data="adm:home")
        builder.adjust(1)
        return builder.as_markup()

    async def show_panel(message: Message, meta: dict) -> None:
        text = "<b>📘 Facebook'ni sozlash</b>\n\n" + render_facebook_status_html(meta)
        markup = keyboard(bool(meta.get("version")))
        try:
            await message.edit_text(text, reply_markup=markup)
        except Exception:
            await message.answer(text, reply_markup=markup)

    @router.callback_query(F.data.startswith("adm:fb"))
    async def callbacks(callback: CallbackQuery, state: FSMContext) -> None:
        message = callback.message
        if message is None or not await allowed(callback.from_user.id):
            await callback.answer()
            return
        action = callback.data.removeprefix("adm:")
        await state.clear()
        if action == "fb_upload":
            if message.chat.type != ChatType.PRIVATE:
                await callback.answer("cookie.txt faqat shaxsiy chatda yuklanadi.", show_alert=True)
                return
            await state.set_state(FacebookFlow.cookie)
            await callback.answer()
            await message.answer(
                "<b>Facebook cookie.txt</b> faylini hujjat qilib yuboring (Netscape formati).\n"
                "⚠️ Alohida akkaunt ishlating: bot foydalanuvchilari shu akkaunt ko'ra oladigan "
                "postlarni yuklay oladi.\nBekor qilish: /cancel"
            )
            return
        if action == "fb_delete":
            builder = InlineKeyboardBuilder()
            builder.button(text="✅ Ha, o'chirish", callback_data="adm:fb_delete_yes")
            builder.button(text="⬅️ Orqaga", callback_data="adm:fb")
            await callback.answer()
            await message.edit_text("Facebook cookie o'chirilsinmi?", reply_markup=builder.as_markup())
            return
        await callback.answer("Tekshirilmoqda..." if action == "fb_check" else None)
        if action == "fb_delete_yes":
            await cookies.delete_cookie()
        if action == "fb_check":
            meta = await cookies.check_live()
            await cookies.notify_if_invalid(callback.bot)
        else:
            meta = await cookies.get_meta()
        await show_panel(message, meta)

    @router.message(FacebookFlow.cookie, F.document)
    async def receive_file(message: Message, state: FSMContext) -> None:
        if (
            not message.from_user
            or not await allowed(message.from_user.id)
            or message.chat.type != ChatType.PRIVATE
        ):
            await delete_quietly(message)
            await state.clear()
            return
        document = message.document
        if (document.file_size or 0) > MAX_COOKIE_BYTES or not (document.file_name or "").lower().endswith(".txt"):
            await delete_quietly(message)
            await message.answer("512 KB gacha bo'lgan <code>.txt</code> fayl yuboring yoki /cancel.")
            return
        buffer = io.BytesIO()
        try:
            await message.bot.download(document, destination=buffer)
        except Exception:
            await message.answer("Faylni o'qib bo'lmadi. Qayta yuboring.")
            return
        finally:
            await delete_quietly(message)
        try:
            await cookies.save_cookie(buffer.getvalue(), uploaded_by=message.from_user.id)
        except FacebookCookieError as exc:
            await message.answer(f"❌ {html.escape(str(exc))}\n\nQayta yuboring yoki /cancel.")
            return
        await state.clear()
        status = await message.answer("✅ Shifrlab saqlandi. 🔍 Sessiya tekshirilmoqda...")
        meta = await cookies.check_live()
        await cookies.notify_if_invalid(message.bot)
        await show_panel(status, meta)

    @router.message(FacebookFlow.cookie, ~F.text.startswith("/"))
    async def not_a_file(message: Message) -> None:
        await delete_quietly(message)
        await message.answer("cookie.txt ni <b>hujjat</b> qilib yuboring yoki /cancel.")

    return router
