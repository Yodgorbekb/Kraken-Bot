"""Admin paneldagi YouTube cookie bo'limi."""
from __future__ import annotations

import html
import io

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.config import Settings
from app.database import Database
from app.services.instagram_cookies import MAX_COOKIE_BYTES
from app.services.youtube_cookies import YouTubeCookieError, YouTubeCookieManager


class YouTubeFlow(StatesGroup):
    cookie = State()


def register_youtube_admin_router(
    settings: Settings, database: Database, cookies: YouTubeCookieManager
) -> Router:
    router = Router(name="youtube-admin")

    async def panel(message: Message) -> None:
        builder = InlineKeyboardBuilder()
        builder.button(text="📤 cookie.txt yuklash", callback_data="adm:yt_upload")
        if await cookies.get_meta():
            builder.button(text="🗑 Cookie o'chirish", callback_data="adm:yt_delete")
        builder.button(text="⬅️ Asosiy menyu", callback_data="adm:home")
        builder.adjust(1)
        await message.answer(
            "<b>▶️ YouTube'ni sozlash</b>\n\n" + await cookies.status_html(),
            reply_markup=builder.as_markup(),
        )

    @router.callback_query(F.data.startswith("adm:yt"))
    async def callbacks(callback: CallbackQuery, state: FSMContext) -> None:
        message = callback.message
        if not isinstance(message, Message) or not await database.is_admin(
            callback.from_user.id, settings.admin_ids
        ):
            await callback.answer()
            return
        await state.clear()
        if callback.data == "adm:yt_upload":
            if message.chat.type != ChatType.PRIVATE:
                await callback.answer("cookie.txt faqat shaxsiy chatda yuklanadi.", show_alert=True)
                return
            await state.set_state(YouTubeFlow.cookie)
            await callback.answer()
            await message.answer(
                "<b>YouTube cookie.txt</b> faylini hujjat qilib yuboring (Netscape formati).\n"
                "⚠️ Alohida Google akkaunt ishlating, asosiysini emas.\nBekor qilish: /cancel"
            )
            return
        await callback.answer()
        if callback.data == "adm:yt_delete":
            await cookies.delete_cookie()
        await panel(message)

    @router.message(YouTubeFlow.cookie, F.document)
    async def receive_file(message: Message, state: FSMContext) -> None:
        if (
            not message.from_user
            or message.chat.type != ChatType.PRIVATE
            or not await database.is_admin(message.from_user.id, settings.admin_ids)
        ):
            await state.clear()
            return
        document = message.document
        buffer = io.BytesIO()
        error = None
        try:
            if (document.file_size or 0) > MAX_COOKIE_BYTES or not (
                document.file_name or ""
            ).lower().endswith(".txt"):
                error = "512 KB gacha bo'lgan <code>.txt</code> fayl yuboring yoki /cancel."
            else:
                await message.bot.download(document, destination=buffer)
                await cookies.save_cookie(buffer.getvalue())
        except YouTubeCookieError as exc:
            error = f"❌ {html.escape(str(exc))}\n\nQayta yuboring yoki /cancel."
        except Exception:
            error = "Faylni o'qib bo'lmadi. Qayta yuboring."
        finally:
            try:
                await message.delete()
            except Exception:
                pass
        if error:
            await message.answer(error)
            return
        await state.clear()
        await message.answer("✅ Shifrlab saqlandi.")
        await panel(message)

    @router.message(YouTubeFlow.cookie, ~F.text.startswith("/"))
    async def not_a_file(message: Message) -> None:
        await message.answer("cookie.txt ni <b>hujjat</b> qilib yuboring yoki /cancel.")

    return router
