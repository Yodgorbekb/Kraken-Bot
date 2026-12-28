from __future__ import annotations

import asyncio
import html
import io
import logging
import shutil
from collections import defaultdict

from aiogram import F, Router
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.config import Settings
from app.database import Database
from app.services.download_queue import DownloadQueue
from app.services.cobalt import CobaltError, test_cobalt_instance
from app.services.instagram_cookies import (
    InstagramCookieError,
    InstagramCookieManager,
    MAX_COOKIE_BYTES,
    render_cookie_status_html,
)
from app.services.userbot_delivery import UserbotDelivery, UserbotLoginError

logger = logging.getLogger(__name__)


class AdminFlow(StatesGroup):
    add_admin = State()
    add_channel = State()
    broadcast_post = State()
    userbot_phone = State()
    userbot_code = State()
    userbot_password = State()
    cobalt_url = State()
    instagram_cookie = State()


def _is_admin_status(status: object) -> bool:
    return str(status) in {
        ChatMemberStatus.ADMINISTRATOR.value,
        ChatMemberStatus.CREATOR.value,
        "administrator",
        "creator",
    }


def _home_keyboard():
    builder = InlineKeyboardBuilder()
    builder.button(text="📊 Statistika", callback_data="adm:stats")
    builder.button(text="👥 Foydalanuvchilar", callback_data="adm:users")
    builder.button(text="📥 Yuklashlar", callback_data="adm:downloads")
    builder.button(text="🛡 Admin boshqaruvi", callback_data="adm:management")
    builder.button(text="📣 Majburiy obuna", callback_data="adm:subscription")
    builder.button(text="🤖 Telegram Userbot", callback_data="adm:userbot")
    builder.button(text="📸 Instagramni sozlash", callback_data="adm:instagram")
    builder.button(text="📘 Facebook'ni sozlash", callback_data="adm:fb")
    builder.button(text="▶️ YouTube'ni sozlash", callback_data="adm:yt")
    builder.button(text="📢 Reklama tarqatish", callback_data="adm:broadcast")
    builder.adjust(2)
    return builder.as_markup()


def _back_keyboard(target: str = "home"):
    builder = InlineKeyboardBuilder()
    builder.button(text="⬅️ Orqaga", callback_data=f"adm:{target}")
    return builder.as_markup()


def _management_keyboard(can_manage_admins: bool):
    builder = InlineKeyboardBuilder()
    if can_manage_admins:
        builder.button(text="➕ Admin qo'shish", callback_data="adm:admin_add")
    builder.button(text="📋 Adminlar ro'yxati", callback_data="adm:admins")
    builder.button(text="➕ Kanal qo'shish", callback_data="adm:channel_add")
    builder.button(text="📚 Kanallar ro'yxati", callback_data="adm:channels")
    builder.button(text="⬅️ Asosiy menyu", callback_data="adm:home")
    builder.adjust(2)
    return builder.as_markup()


def _subscription_keyboard(enabled: bool):
    builder = InlineKeyboardBuilder()
    builder.button(
        text="🔴 Majburiy obunani o'chirish" if enabled
        else "🟢 Majburiy obunani yoqish",
        callback_data="adm:subscription_toggle",
    )
    builder.button(text="📚 Kanallarni boshqarish", callback_data="adm:channels")
    builder.button(text="⬅️ Asosiy menyu", callback_data="adm:home")
    builder.adjust(1)
    return builder.as_markup()


def build_admin_router(
    settings: Settings,
    database: Database,
    userbot: UserbotDelivery,
    queue: DownloadQueue,
    instagram_cookies: InstagramCookieManager | None = None,
) -> Router:
    router = Router(name="private-admin")
    ig_cookies = instagram_cookies or InstagramCookieManager(settings, database)
    pending_broadcasts: dict[int, tuple[int, int]] = {}
    broadcast_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def allowed(user_id: int) -> bool:
        return await database.is_admin(user_id, settings.admin_ids)

    async def owner_only(user_id: int) -> bool:
        return user_id in settings.admin_ids

    async def show_home(message: Message) -> None:
        await message.answer(
            "<b>TortibOl | Boshqaruv paneli</b>\n"
            "Kerakli bo'limni tanlang:",
            reply_markup=_home_keyboard(),
        )

    def _instagram_keyboard(has_cookie: bool):
        builder = InlineKeyboardBuilder()
        if has_cookie:
            builder.button(text="♻️ Cookie almashtirish", callback_data="adm:ig_cookie_replace")
            builder.button(text="🧪 Statusni tekshirish", callback_data="adm:ig_cookie_check")
            builder.button(text="🗑 Cookie o'chirish", callback_data="adm:ig_cookie_delete")
        else:
            builder.button(text="📤 cookie.txt yuklash", callback_data="adm:ig_cookie_replace")
        builder.button(text="🔄 Holatni yangilash", callback_data="adm:instagram")
        builder.button(text="⚙️ Cobalt sozlamalari", callback_data="adm:cobalt_menu")
        builder.button(text="📖 Qo'llanma", callback_data="adm:instagram_help")
        builder.button(text="⬅️ Asosiy menyu", callback_data="adm:home")
        builder.adjust(1)
        return builder.as_markup()

    async def _build_instagram_panel_text(meta: dict) -> tuple[str, bool]:
        has_cookie = bool(meta.get("version"))
        cobalt_url = await database.get_setting(
            "cobalt_api_url",
            settings.cobalt_api_url,
        )
        cobalt_line = (
            f"<b>Cobalt fallback:</b> 🟢 sozlangan (<code>{html.escape(cobalt_url)}</code>)"
            if cobalt_url
            else "<b>Cobalt fallback:</b> ⚪ ulanmagan"
        )
        text = (
            "<b>📸 Instagramni sozlash</b>\n\n"
            f"{render_cookie_status_html(meta)}\n\n"
            f"{cobalt_line}"
        )
        return text, has_cookie

    async def edit_or_send(
        message: Message,
        text: str,
        reply_markup=None,
    ) -> None:
        try:
            await message.edit_text(text, reply_markup=reply_markup)
        except TelegramAPIError:
            await message.answer(text, reply_markup=reply_markup)

    async def render_channels(message: Message) -> None:
        channels = await database.list_channels()
        builder = InlineKeyboardBuilder()
        lines = ["<b>📚 Obuna kanallari</b>\n"]

        if not channels:
            lines.append("Hozircha kanal qo'shilmagan.")
        else:
            for channel in channels:
                title = html.escape(channel["title"])
                chat_id = str(channel["chat_id"])
                lines.append(f"• <b>{title}</b> — <code>{chat_id}</code>")
                safe_id = chat_id.replace(":", "")
                builder.button(
                    text=f"🗑 {channel['title'][:30]}",
                    callback_data=f"adm:channel_del:{safe_id}",
                )

        builder.button(text="➕ Kanal qo'shish", callback_data="adm:channel_add")
        builder.button(text="⬅️ Obuna sozlamalari", callback_data="adm:subscription")
        builder.adjust(1)
        await edit_or_send(message, "\n".join(lines), builder.as_markup())

    @router.message(Command("admin"))
    async def admin_command(message: Message, state: FSMContext) -> None:
        if message.from_user is None or not await allowed(message.from_user.id):
            return
        await state.clear()
        await show_home(message)

    @router.callback_query(
        F.data.startswith("adm:")
        & (F.data != "adm:broadcast_confirm")
        & (F.data != "adm:broadcast_cancel")
        & ~F.data.startswith("adm:fb")
        & ~F.data.startswith("adm:yt")
    )
    async def admin_callbacks(callback: CallbackQuery, state: FSMContext) -> None:
        if not await allowed(callback.from_user.id):
            await callback.answer()
            return

        action_parts = (callback.data or "").split(":", 2)
        action = action_parts[1] if len(action_parts) > 1 else ""
        argument = action_parts[2] if len(action_parts) > 2 else ""
        message = callback.message
        if message is None:
            await callback.answer()
            return

        if action == "home":
            await state.clear()
            await edit_or_send(
                message,
                "<b>TortibOl | Boshqaruv paneli</b>\nKerakli bo'limni tanlang:",
                _home_keyboard(),
            )

        elif action == "stats":
            stats = await database.get_statistics()
            text = (
                "<b>📊 Umumiy statistika</b>\n\n"
                f"👥 Jami foydalanuvchilar: <b>{stats['users']}</b>\n"
                f"🚫 Bloklaganlar: <b>{stats['blocked']}</b>\n"
                f"⬇️ Jami yuklashlar: <b>{stats['downloads']}</b>\n"
                f"✅ Muvaffaqiyatli: <b>{stats['success']}</b>\n"
                f"❌ Xatolar: <b>{stats['failed']}</b>\n"
                f"⏳ Faol/navbat: <b>{stats['active']}</b>\n"
                f"📅 Bugun: <b>{stats['today']}</b>\n\n"
                f"📥 Navbat: <b>{queue.queued_count}</b>\n"
                f"⚙️ Workerlar: <b>{queue.active_count}/{queue.worker_count}</b>"
            )
            await edit_or_send(message, text, _back_keyboard())

        elif action == "users":
            summary = await database.get_user_summary()
            await edit_or_send(
                message,
                "<b>👥 Foydalanuvchilar</b>\n\n"
                f"Jami: <b>{summary['total']}</b>\n"
                f"Bugun faol: <b>{summary['active_today']}</b>\n"
                f"Botni bloklagan: <b>{summary['blocked']}</b>",
                _back_keyboard(),
            )

        elif action == "downloads":
            try:
                free_mb = shutil.disk_usage(settings.download_dir).free // (1024 * 1024)
            except OSError:
                free_mb = -1
            platform_stats = await database.get_platform_statistics()
            recent_errors = await database.get_recent_download_errors(5)
            platform_lines = [
                f"• {html.escape(platform)}: jami {data['total']}, "
                f"✅ {data['success']}, ❌ {data['failed']}, ⏳ {data['active']}"
                for platform, data in platform_stats.items()
            ]
            error_lines = [
                f"• #{item['id']} {html.escape(str(item['platform']))}: "
                f"{html.escape(str(item.get('error') or '')[:130])}"
                for item in recent_errors
            ]
            details = (
                "\n".join(platform_lines) if platform_lines
                else "Hali download statistikasi yo'q."
            )
            errors = "\n".join(error_lines) if error_lines else "Oxirgi xatolar yo'q."
            await edit_or_send(
                message,
                "<b>📥 Yuklashlar diagnostikasi</b>\n\n"
                "<b>Media navbati:</b>\n"
                f"Kutmoqda: <b>{queue.queued_count}</b> | Faol: <b>{queue.active_count}</b>\n"
                f"Workerlar: <b>{queue.worker_count}</b> | Qabul qilingan: <b>{queue.accepted_count}</b>\n"
                f"Disk rezervi: <b>{queue.reserved_bytes // (1024 * 1024)} MB</b>\n\n"
                f"Bo'sh disk: <b>{free_mb if free_mb >= 0 else 'aniqlanmadi'} MB</b>\n\n"
                f"<b>Platformalar:</b>\n{details}\n\n"
                f"<b>Oxirgi xatolar:</b>\n{errors}\n\n"
                "Navbat foydalanuvchilar o'rtasida round-robin tartibida ishlaydi.",
                _back_keyboard(),
            )

        elif action == "management":
            await edit_or_send(
                message,
                "<b>🛡 Boshqaruv</b>\nAdminlar va obuna kanallarini shu bo'limdan boshqaring.",
                _management_keyboard(await owner_only(callback.from_user.id)),
            )

        elif action == "admin_add":
            if not await owner_only(callback.from_user.id):
                await callback.answer("Faqat owner admin qo'sha oladi.", show_alert=True)
                return
            await state.set_state(AdminFlow.add_admin)
            builder = InlineKeyboardBuilder()
            builder.button(text="❌ Bekor qilish", callback_data="adm:cancel")
            await edit_or_send(
                message,
                "Yangi adminning raqamli Telegram ID'sini yuboring.\n"
                "Masalan: <code>123456789</code>",
                builder.as_markup(),
            )

        elif action == "admins":
            admins = await database.list_admins(settings.admin_ids)
            lines = ["<b>👮 Adminlar ro'yxati</b>\n"]
            builder = InlineKeyboardBuilder()
            for item in admins:
                role = html.escape(item["role"])
                uid = int(item["user_id"])
                lines.append(f"• <code>{uid}</code> — {role}")
                if item["role"] != "owner" and await owner_only(callback.from_user.id):
                    builder.button(
                        text=f"🗑 {uid}",
                        callback_data=f"adm:admin_del:{uid}",
                    )
            builder.button(text="⬅️ Boshqaruv", callback_data="adm:management")
            builder.adjust(2)
            await edit_or_send(message, "\n".join(lines), builder.as_markup())

        elif action == "admin_del":
            if not await owner_only(callback.from_user.id):
                await callback.answer("Faqat owner admin o'chira oladi.", show_alert=True)
                return
            if not argument.isdigit():
                await callback.answer("ID noto'g'ri.", show_alert=True)
                return
            removed = await database.remove_admin(int(argument), settings.admin_ids)
            await callback.answer("Admin o'chirildi." if removed else "Owner o'chirilmaydi.")
            admins = await database.list_admins(settings.admin_ids)
            lines = ["<b>👮 Adminlar ro'yxati</b>\n"]
            builder = InlineKeyboardBuilder()
            for item in admins:
                uid = int(item["user_id"])
                lines.append(f"• <code>{uid}</code> — {html.escape(item['role'])}")
                if item["role"] != "owner":
                    builder.button(text=f"🗑 {uid}", callback_data=f"adm:admin_del:{uid}")
            builder.button(text="⬅️ Boshqaruv", callback_data="adm:management")
            builder.adjust(2)
            await edit_or_send(message, "\n".join(lines), builder.as_markup())
            return

        elif action == "channel_add":
            await state.set_state(AdminFlow.add_channel)
            builder = InlineKeyboardBuilder()
            builder.button(text="❌ Bekor qilish", callback_data="adm:cancel")
            await edit_or_send(
                message,
                "<b>➕ Kanal qo'shish</b>\n\n"
                "Kanalning @username yoki raqamli ID'sini yuboring.\n"
                "Bot o'sha kanalning administratori bo'lishi shart.\n"
                "Masalan: <code>@my_channel</code>",
                builder.as_markup(),
            )

        elif action == "channels":
            await render_channels(message)

        elif action == "channel_del":
            await database.remove_channel(argument)
            remaining_channels = await database.list_channels()
            if not remaining_channels:
                await database.set_setting("mandatory_subscription", "0")
            await callback.answer("Kanal o'chirildi.")
            await render_channels(message)
            return

        elif action == "subscription":
            enabled = await database.get_setting("mandatory_subscription", "0") == "1"
            channels = await database.list_channels()
            text = (
                "<b>📣 Majburiy obuna</b>\n\n"
                f"Holati: <b>{'YOQILGAN' if enabled else 'O‘CHIRILGAN'}</b>\n"
                f"Kanallar: <b>{len(channels)}</b>\n\n"
                "Yoqilganda foydalanuvchi /start bosganda va yuklashdan oldin "
                "barcha kanallarga obuna ekanligi tekshiriladi."
            )
            await edit_or_send(message, text, _subscription_keyboard(enabled))

        elif action == "subscription_toggle":
            enabled = await database.get_setting("mandatory_subscription", "0") == "1"
            if enabled:
                await database.set_setting("mandatory_subscription", "0")
                await callback.answer("Majburiy obuna o'chirildi.")
            else:
                channels = await database.list_channels()
                if not channels:
                    await callback.answer(
                        "Avval kamida bitta kanal qo'shing.",
                        show_alert=True,
                    )
                    return

                bot_me = await callback.bot.get_me()
                not_admin: list[str] = []
                for channel in channels:
                    try:
                        lookup = channel["chat_id"]
                        if str(lookup).lstrip("-").isdigit():
                            lookup = int(lookup)
                        member = await callback.bot.get_chat_member(
                            chat_id=lookup,
                            user_id=bot_me.id,
                        )
                        if not _is_admin_status(member.status):
                            not_admin.append(channel["title"])
                    except TelegramAPIError:
                        not_admin.append(channel["title"])

                if not_admin:
                    await callback.answer(
                        "Bot quyidagi kanallarda admin emas: " + ", ".join(not_admin),
                        show_alert=True,
                    )
                    return

                await database.set_setting("mandatory_subscription", "1")
                await callback.answer("Majburiy obuna yoqildi.")

            enabled = await database.get_setting("mandatory_subscription", "0") == "1"
            await edit_or_send(
                message,
                f"<b>📣 Majburiy obuna</b>\nHolati: <b>{'YOQILGAN' if enabled else 'O‘CHIRILGAN'}</b>",
                _subscription_keyboard(enabled),
            )
            return

        elif action == "userbot":
            state_text = "🟢 Ulangan" if userbot.ready else (
                "🟠 Login qilinmagan" if userbot.credentials_ready else "🔴 API sozlamalari yo'q"
            )
            username = f"@{html.escape(userbot.username)}" if userbot.username else "—"
            builder = InlineKeyboardBuilder()
            builder.button(
                text="🔐 Telegram akkauntni ulash / qayta login",
                callback_data="adm:userbot_login",
            )
            builder.button(text="🔄 Holatni yangilash", callback_data="adm:userbot")
            if userbot.ready:
                builder.button(text="🚪 Telegram akkauntdan chiqish", callback_data="adm:userbot_logout")
            builder.button(text="⬅️ Asosiy menyu", callback_data="adm:home")
            builder.adjust(1)
            await edit_or_send(
                message,
                "<b>🤖 Telegram Userbot boshqaruvi</b>\n\n"
                f"<b>Holat:</b> {state_text}\n"
                f"<b>Akkaunt:</b> {username}\n"
                f"<b>Telegram ID:</b> <code>{userbot.user_id or '—'}</code>\n"
                f"<b>API ID:</b> {'sozlangan' if settings.userbot_api_id else 'yo‘q'}\n"
                f"<b>API HASH:</b> {'sozlangan' if settings.userbot_api_hash else 'yo‘q'}\n"
                f"<b>Katta fayl limiti:</b> {settings.userbot_max_file_mb} MB\n\n"
                "Login uchun telefon raqam, Telegram yuborgan tasdiqlash kodi va kerak bo'lsa 2FA parolini "
                "shu shaxsiy chatda ketma-ket kiriting. Maxfiy xabarlar qabul qilingach o'chiriladi. "
                "Sessiya shifrlanib server bazasida saqlanadi.",
                builder.as_markup(),
            )

        elif action == "userbot_login":
            if not await owner_only(callback.from_user.id):
                await callback.answer("Telegram akkauntini faqat owner ulashi mumkin.", show_alert=True)
                return
            if message.chat.type != ChatType.PRIVATE:
                await callback.answer("Loginni bot bilan shaxsiy chatda bajaring.", show_alert=True)
                return
            if not userbot.credentials_ready:
                await callback.answer("USERBOT_API_ID va USERBOT_API_HASH .env faylida kerak.", show_alert=True)
                return
            await state.clear()
            await state.set_state(AdminFlow.userbot_phone)
            await edit_or_send(
                message,
                "<b>Telegram Userbot login</b>\n\n"
                "Akkaunt telefon raqamini xalqaro formatda yuboring.\n"
                "Masalan: <code>+998901234567</code>\n\n"
                "Keyingi bosqichda Telegram yuborgan tasdiqlash kodi so'raladi. "
                "Bu bosqichni faqat shaxsiy chatda bajaring.",
                _back_keyboard("userbot"),
            )

        elif action == "userbot_logout":
            if not await owner_only(callback.from_user.id):
                await callback.answer("Faqat owner akkauntni uzishi mumkin.", show_alert=True)
                return
            await userbot.logout()
            await callback.answer("Telegram Userbot sessiyasi uzildi.")
            await edit_or_send(
                message,
                "🚪 Telegram Userbot akkaunti uzildi va saqlangan shifrlangan sessiya o'chirildi.",
                _back_keyboard("userbot"),
            )
            return

        elif action == "userbot_reconnect":
            await callback.answer("Userbot ulanmoqda...")
            await userbot.close()
            await userbot.start()
            await message.answer(
                "🟢 Userbot ulandi." if userbot.ready
                else "🔴 Userbot ulanmagan. Login bo'limini tekshiring."
            )
            return

        elif action == "userbot_help":
            await edit_or_send(
                message,
                "<b>Telegram Userbot login</b>\n\n"
                "1. Telegram akkaunt telefon raqamini kiriting.\n"
                "2. Telegram yuborgan kodni shu shaxsiy chatga yuboring.\n"
                "3. 2FA yoqilgan bo'lsa, keyingi xabarda parolni kiriting.\n"
                "4. Sessiya muvaffaqiyatli bo'lsa shifrlanib bazaga yoziladi.\n\n"
                "Telefon, tasdiqlash kodi va 2FA parolini faqat owner so'rovi qabul qiladi. "
                "Ular logga yozilmaydi va qabul qilingach Telegram xabari o'chiriladi.",
                _back_keyboard("userbot"),
            )

        elif action == "instagram":
            meta = await ig_cookies.get_meta()
            # Catch local sessionid expiry immediately when opening panel.
            if meta.get("version") and meta.get("expires_at"):
                bundle = await ig_cookies.prepare_for_download()
                if bundle.expired_now and bundle.cookie_version:
                    await ig_cookies.notify_admins_expired(
                        callback.bot,
                        cookie_version=bundle.cookie_version,
                        status=bundle.status,
                        error_message=bundle.expired_reason or "Instagram cookie muddati tugagan.",
                    )
                meta = await ig_cookies.get_meta()
            text, has_cookie = await _build_instagram_panel_text(meta)
            await edit_or_send(message, text, _instagram_keyboard(has_cookie))

        elif action == "ig_cookie_replace":
            if message.chat.type != ChatType.PRIVATE:
                await callback.answer(
                    "Xavfsizlik uchun cookie.txt faqat shaxsiy chatda yuklanadi.",
                    show_alert=True,
                )
                return
            await state.set_state(AdminFlow.instagram_cookie)
            await edit_or_send(
                message,
                "<b>📤 Yangi Instagram cookie.txt yuklash</b>\n\n"
                "Brauzerdan Netscape formatida eksport qilingan <code>cookie.txt</code> "
                "faylini hujjat (Document) sifatida shu yerga yuboring.\n\n"
                "• Maksimal hajm: <b>512 KB</b>\n"
                "• Faqat <code>instagram.com</code> cookie'lari filtrlab olinadi; "
                "boshqa saytlarga tegishli qatorlar o'chiriladi.\n"
                "• Yuborilgan xabar darhol o'chiriladi va cookie bazada "
                "Fernet bilan shifrlanib saqlanadi.\n\n"
                "Bekor qilish: /cancel",
                _back_keyboard("instagram"),
            )

        elif action == "ig_cookie_check":
            meta = await ig_cookies.get_meta()
            if not meta.get("version"):
                await callback.answer("Avval cookie.txt yuklang.", show_alert=True)
                return
            await callback.answer("Instagram cookie tekshirilmoqda...")
            checked = await ig_cookies.check_live(respect_throttle=False)
            if checked.get("status") in {"expired", "challenge", "decrypt_error"}:
                await ig_cookies.notify_admins_expired(
                    callback.bot,
                    cookie_version=checked.get("version"),
                    status=str(checked.get("status")),
                    error_message=str(checked.get("last_error") or "Instagram cookie eskirgan."),
                )
                checked = await ig_cookies.get_meta()
            text, has_cookie = await _build_instagram_panel_text(checked)
            await edit_or_send(message, text, _instagram_keyboard(has_cookie))
            return

        elif action == "ig_cookie_delete":
            meta = await ig_cookies.get_meta()
            if not meta.get("version"):
                await callback.answer("O'chiriladigan cookie yo'q.", show_alert=True)
                return
            confirm_kb = InlineKeyboardBuilder()
            confirm_kb.button(text="✅ Ha, o'chirish", callback_data="adm:ig_cookie_delete_confirm")
            confirm_kb.button(text="❌ Bekor qilish", callback_data="adm:instagram")
            confirm_kb.adjust(1)
            await edit_or_send(
                message,
                "<b>Instagram cookie'sini o'chirishni tasdiqlaysizmi?</b>\n\n"
                "Shifrlangan cookie bazadan butunlay o'chiriladi va bot anonim rejimda ishlaydi.",
                confirm_kb.as_markup(),
            )

        elif action == "ig_cookie_delete_confirm":
            await ig_cookies.delete_cookie()
            await callback.answer("Cookie o'chirildi.")
            meta = await ig_cookies.get_meta()
            text, has_cookie = await _build_instagram_panel_text(meta)
            await edit_or_send(message, text, _instagram_keyboard(has_cookie))
            return

        elif action == "cobalt_menu":
            configured_url = await database.get_setting(
                "cobalt_api_url",
                settings.cobalt_api_url,
            )
            configured = bool(configured_url)
            builder = InlineKeyboardBuilder()
            builder.button(text="➕ Cobalt server URL kiritish", callback_data="adm:cobalt_set")
            if configured:
                builder.button(text="🧪 Cobalt ulanishini tekshirish", callback_data="adm:cobalt_test")
                builder.button(text="🗑 Cobalt URL'ni o'chirish", callback_data="adm:cobalt_clear")
            builder.button(text="⬅️ Instagram sozlamalari", callback_data="adm:instagram")
            builder.adjust(1)
            if configured:
                url_text = html.escape(configured_url)
                key_text = "bor" if settings.cobalt_api_key else "yo'q"
                detail = (
                    f"<b>Holat:</b> 🟢 Sozlangan\n"
                    f"<b>Cobalt API:</b> <code>{url_text}</code>\n"
                    f"<b>API key:</b> {key_text}"
                )
            else:
                detail = (
                    "<b>Holat:</b> ⚪ Ulanmagan\n\n"
                    "O'zingiz boshqaradigan Cobalt server URL'ini kiritsangiz, u qo'shimcha fallback bo'ladi."
                )
            await edit_or_send(
                message,
                f"<b>⚙️ Cobalt fallback sozlamalari</b>\n\n{detail}",
                builder.as_markup(),
            )

        elif action == "cobalt_set":
            if not await owner_only(callback.from_user.id):
                await callback.answer("Faqat owner Cobalt serverini sozlaydi.", show_alert=True)
                return
            await state.set_state(AdminFlow.cobalt_url)
            await edit_or_send(
                message,
                "<b>Self-hosted Cobalt API URL</b>\n\n"
                "O'zingiz boshqaradigan Cobalt instansiyasining base URL'ini yuboring.\n"
                "Masalan: <code>https://cobalt.example.com</code>\n\n"
                "URL oxiriga / qo'shishingiz shart emas. Public, begona API instansiyasini "
                "ruxsatsiz ishlatmang. Bekor qilish: /cancel",
                _back_keyboard("instagram"),
            )

        elif action == "cobalt_clear":
            if not await owner_only(callback.from_user.id):
                await callback.answer("Faqat owner Cobalt URL'ni o'chirishi mumkin.", show_alert=True)
                return
            await database.set_setting("cobalt_api_url", "")
            await callback.answer("Cobalt URL o'chirildi.")
            await edit_or_send(
                message,
                "Cobalt server sozlamasi o'chirildi. Bot direct public extractors bilan ishlaydi.",
                _back_keyboard("instagram"),
            )
            return

        elif action == "cobalt_test":
            if not await owner_only(callback.from_user.id):
                await callback.answer("Faqat owner diagnostika qila oladi.", show_alert=True)
                return
            configured_url = await database.get_setting(
                "cobalt_api_url",
                settings.cobalt_api_url,
            )
            if not configured_url:
                await callback.answer("Avval Cobalt URL kiriting.", show_alert=True)
                return
            try:
                result = await test_cobalt_instance(
                    configured_url,
                    settings.cobalt_api_key,
                )
                await callback.answer("✅ Cobalt javob berdi.")
                await edit_or_send(
                    message,
                    "✅ <b>Cobalt API javob berdi.</b>\n"
                    f"<code>{html.escape(result[:400])}</code>",
                    _back_keyboard("instagram"),
                )
            except CobaltError as exc:
                await callback.answer(str(exc)[:180], show_alert=True)
            return

        elif action == "instagram_help":
            await edit_or_send(
                message,
                "<b>Instagram sozlash qo'llanmasi</b>\n\n"
                "<b>1. cookie.txt olish:</b>\n"
                "• Alohida (asosiy bo'lmagan) Instagram akkauntdan brauzerda kiring.\n"
                "• <i>Get cookies.txt LOCALLY</i> yoki <i>Cookie-Editor</i> kengaytmasi orqali "
                "<b>Netscape</b> formatida <code>cookie.txt</code> eksport qiling.\n"
                "• Faylni <b>Instagramni sozlash → cookie.txt yuklash</b> tugmasi orqali yuboring.\n\n"
                "<b>2. Xavfsizlik:</b>\n"
                "• Yuborilgan Telegram xabari darhol o'chiriladi.\n"
                "• Faqat <code>instagram.com</code> cookie'lari saqlanadi.\n"
                "• Baza ichida cookie AccountVault (Fernet) bilan shifrlanadi.\n"
                "• Yuklash paytida faqat RAM (<code>/dev/shm</code>, <code>0600</code>) vaqtinchalik "
                "faylga ochiladi va tugashi bilan nol bilan ustidan yozilib o'chiriladi.\n\n"
                "<b>3. Avtomatik ogohlantirish:</b>\n"
                "• Cookie muddati tugasa yoki Instagram login/challenge talab qilsa, "
                "faqat adminlarga darhol <i>«cookie eskirdi — almashtiring!»</i> xabari yuboriladi.\n\n"
                "<b>4. Yuklash tartibi:</b>\n"
                "Cobalt (sozlangan bo'lsa) → gallery-dl (karusel, rasm, Story, Highlight, Reel) → "
                "yt-dlp fallback (Reel, IGTV, Story).",
                _back_keyboard("instagram"),
            )

        elif action == "broadcast":
            await state.set_state(AdminFlow.broadcast_post)
            builder = InlineKeyboardBuilder()
            builder.button(text="❌ Bekor qilish", callback_data="adm:cancel")
            await edit_or_send(
                message,
                "<b>📢 Reklama tayyorlash</b>\n\n"
                "Endi tarqatmoqchi bo'lgan bitta xabaringizni yuboring: "
                "matn, rasm, video yoki hujjat.\n"
                "Men uni preview qilib, tasdiqlash tugmasini chiqaraman.",
                builder.as_markup(),
            )

        elif action == "cancel":
            await userbot.cancel_login()
            await state.clear()
            await edit_or_send(
                message,
                "<b>TortibOl | Boshqaruv paneli</b>\nKerakli bo'limni tanlang:",
                _home_keyboard(),
            )

        await callback.answer()

    async def delete_sensitive_message(message: Message) -> None:
        try:
            await message.delete()
        except Exception:
            # Never log message text; the Telegram message may contain a secret.
            pass

    async def account_login_owner(message: Message, state: FSMContext) -> bool:
        if not message.from_user or not await owner_only(message.from_user.id):
            await state.clear()
            return False
        if message.chat.type != ChatType.PRIVATE:
            await delete_sensitive_message(message)
            await state.clear()
            return False
        return True

    @router.message(AdminFlow.cobalt_url, F.text & ~F.text.startswith("/"))
    async def receive_cobalt_url(message: Message, state: FSMContext) -> None:
        if not message.from_user or not await owner_only(message.from_user.id):
            await state.clear()
            return
        value = (message.text or "").strip().rstrip("/")
        try:
            await test_cobalt_instance(value, settings.cobalt_api_key)
        except CobaltError as exc:
            await message.answer(
                f"❌ {html.escape(str(exc))}\n"
                "URL'ni qayta yuboring yoki /cancel yozing."
            )
            return
        await database.set_setting("cobalt_api_url", value)
        await state.clear()
        await message.answer(
            "✅ Cobalt serveri javob berdi va URL saqlandi. "
            "Instagram bo'limida holatni tekshirishingiz mumkin."
        )

    @router.message(AdminFlow.userbot_phone, F.text & ~F.text.startswith("/"))
    async def receive_userbot_phone(message: Message, state: FSMContext) -> None:
        if not await account_login_owner(message, state):
            return
        phone = message.text or ""
        await delete_sensitive_message(message)
        try:
            await userbot.begin_login(phone)
        except UserbotLoginError as exc:
            await message.answer(f"❌ {html.escape(str(exc))}\nTelefon raqamini qayta kiriting yoki /cancel.")
            return
        finally:
            phone = ""
        await state.set_state(AdminFlow.userbot_code)
        await message.answer(
            "📨 Telegram tasdiqlash kodi yuborildi. Kodni yuboring; xabar qabul qilingach o'chiriladi.\n"
            "/cancel — bekor qilish"
        )

    @router.message(AdminFlow.userbot_code, F.text & ~F.text.startswith("/"))
    async def receive_userbot_code(message: Message, state: FSMContext) -> None:
        if not await account_login_owner(message, state):
            return
        code = message.text or ""
        await delete_sensitive_message(message)
        try:
            authorized = await userbot.complete_login_code(code)
        except UserbotLoginError as exc:
            await message.answer(f"❌ {html.escape(str(exc))}\nYangi kodni yuboring yoki /cancel.")
            return
        finally:
            code = ""
        if not authorized:
            await state.set_state(AdminFlow.userbot_password)
            await message.answer(
                "🔐 Telegram akkauntida 2FA yoqilgan. Endi 2FA parolingizni yuboring.\n"
                "Xabar qabul qilingach o'chiriladi. /cancel — bekor qilish"
            )
            return
        await state.clear()
        await message.answer(
            f"✅ <b>Telegram Userbot ulandi:</b> @{html.escape(userbot.username or 'user')}\n"
            "Sessiya shifrlanib server bazasida saqlandi. Keyingi restartlarda avtomatik ulanadi."
        )

    @router.message(AdminFlow.userbot_password, F.text & ~F.text.startswith("/"))
    async def receive_userbot_password(message: Message, state: FSMContext) -> None:
        if not await account_login_owner(message, state):
            return
        password = message.text or ""
        await delete_sensitive_message(message)
        try:
            await userbot.complete_login_password(password)
        except UserbotLoginError as exc:
            await message.answer(f"❌ {html.escape(str(exc))}\n2FA parolini qayta yuboring yoki /cancel.")
            return
        finally:
            password = ""
        await state.clear()
        await message.answer(
            f"✅ <b>Telegram Userbot ulandi:</b> @{html.escape(userbot.username or 'user')}\n"
            "Sessiya shifrlanib server bazasida saqlandi."
        )

    @router.message(Command("cancel"))
    async def cancel_account_login(message: Message, state: FSMContext) -> None:
        current = await state.get_state()
        if current:
            if any(
                key in current
                for key in ("userbot_phone", "userbot_code", "userbot_password")
            ):
                await userbot.cancel_login()
            await state.clear()
            await message.answer("Joriy admin jarayoni bekor qilindi.")

    @router.message(AdminFlow.add_admin, F.text)
    async def receive_admin_id(message: Message, state: FSMContext) -> None:
        if not message.from_user or not await owner_only(message.from_user.id):
            await state.clear()
            return
        value = (message.text or "").strip()
        if not value.isdigit():
            await message.answer("Faqat raqamli Telegram ID yuboring. Bekor qilish uchun panelga qayting.")
            return
        user_id = int(value)
        if user_id in settings.admin_ids:
            await message.answer("Bu foydalanuvchi allaqachon owner.")
        else:
            await database.add_admin(user_id)
            await message.answer(f"✅ <code>{user_id}</code> adminlar ro'yxatiga qo'shildi.")
        await state.clear()
        await show_home(message)

    @router.message(AdminFlow.add_channel, F.text)
    async def receive_channel(message: Message, state: FSMContext) -> None:
        if not message.from_user or not await allowed(message.from_user.id):
            await state.clear()
            return

        raw = (message.text or "").strip()
        if not raw:
            await message.answer("Kanal username yoki ID yuboring.")
            return

        lookup: int | str = raw
        if raw.startswith("@"):
            lookup = raw
        elif raw.lstrip("-").isdigit():
            lookup = int(raw)
        elif "t.me/" in raw:
            candidate = raw.split("t.me/", 1)[1].split("?", 1)[0].strip("/")
            if candidate.startswith("+"):
                await message.answer(
                    "Private invite linkdan kanal ID aniqlab bo'lmaydi. "
                    "Private kanal uchun uning raqamli -100... ID'sini yuboring."
                )
                return
            lookup = "@" + candidate.lstrip("@")
        else:
            lookup = "@" + raw.lstrip("@")

        try:
            chat = await message.bot.get_chat(lookup)
            bot_me = await message.bot.get_me()
            bot_member = await message.bot.get_chat_member(
                chat_id=chat.id,
                user_id=bot_me.id,
            )
        except TelegramAPIError:
            await message.answer(
                "Kanal topilmadi yoki bot kanalni ko'ra olmayapti. "
                "Kanal username/ID'sini tekshiring va botni kanalga qo'shing."
            )
            return

        if not _is_admin_status(bot_member.status):
            await message.answer(
                "❌ Bot bu kanalda administrator emas.\n"
                "Avval botni kanalga admin qilib qo'shing, so'ng username'ni qayta yuboring."
            )
            return

        invite_url = chat.invite_link
        if not invite_url and chat.username:
            invite_url = f"https://t.me/{chat.username}"
        if not invite_url:
            try:
                invite_url = await message.bot.export_chat_invite_link(chat.id)
            except TelegramAPIError:
                await message.answer(
                    "Bot admin, lekin private kanal uchun taklif havolasini yarata olmadi. "
                    "Botga 'Invite Users' huquqini bering va qayta urinib ko'ring."
                )
                return

        await database.add_channel(
            str(chat.id),
            chat.title or str(chat.id),
            invite_url,
        )
        await state.clear()
        await message.answer(
            f"✅ <b>{html.escape(chat.title or str(chat.id))}</b> obuna kanaliga qo'shildi.\n"
            "Bot kanal administratori ekanligi tasdiqlandi."
        )
        await show_home(message)

    @router.message(AdminFlow.instagram_cookie, F.document)
    async def receive_instagram_cookie_file(message: Message, state: FSMContext) -> None:
        if not message.from_user or not await allowed(message.from_user.id):
            await delete_sensitive_message(message)
            await state.clear()
            return
        if message.chat.type != ChatType.PRIVATE:
            await delete_sensitive_message(message)
            await state.clear()
            return

        document = message.document
        filename = (document.file_name or "").lower()
        mime_type = (document.mime_type or "").lower()
        if not (filename.endswith(".txt") or mime_type == "text/plain"):
            await delete_sensitive_message(message)
            await message.answer(
                "Faqat <code>.txt</code> (Netscape cookie.txt) fayl yuboring. Bekor qilish: /cancel"
            )
            return
        if document.file_size and document.file_size > MAX_COOKIE_BYTES:
            await delete_sensitive_message(message)
            await message.answer(
                "Fayl hajmi 512 KB dan oshmasligi kerak. Faqat Instagram cookie'larini eksport qiling."
            )
            return

        buffer = io.BytesIO()
        raw_bytes = b""
        try:
            await message.bot.download(document, destination=buffer)
            raw_bytes = buffer.getvalue()
        except Exception as exc:
            logger.warning("Could not download uploaded cookie file (%s).", type(exc).__name__)
            await message.answer("cookie.txt faylini Telegram'dan o'qib bo'lmadi. Qayta urinib ko'ring.")
            return
        finally:
            await delete_sensitive_message(message)
            buffer.seek(0)
            buffer.truncate(0)

        try:
            parsed, _ = await ig_cookies.save_cookie(
                raw_bytes,
                uploaded_by=message.from_user.id,
            )
        except InstagramCookieError as exc:
            await message.answer(
                f"❌ {html.escape(str(exc))}\n\nQayta yuboring yoki /cancel bosing.",
                reply_markup=_back_keyboard("instagram"),
            )
            return
        finally:
            raw_bytes = b""

        await state.clear()
        checking_msg = await message.answer(
            f"✅ <b>cookie.txt shifrlanib saqlandi</b>\n"
            f"Saqlangan Instagram cookie qatorlari: <b>{parsed.kept_count}</b> | "
            f"Tashlab yuborilgan begona domenlar: <b>{parsed.dropped_foreign_count}</b>\n\n"
            "🔍 Instagram akkaunt sessiyasi jonli tekshirilmoqda..."
        )
        checked = await ig_cookies.check_live(respect_throttle=False)
        if checked.get("status") in {"expired", "challenge", "decrypt_error"}:
            await ig_cookies.notify_admins_expired(
                message.bot,
                cookie_version=checked.get("version"),
                status=str(checked.get("status")),
                error_message=str(checked.get("last_error") or "Instagram cookie eskirgan."),
            )
            checked = await ig_cookies.get_meta()
        text, has_cookie = await _build_instagram_panel_text(checked)
        await edit_or_send(checking_msg, text, _instagram_keyboard(has_cookie))

    @router.message(AdminFlow.instagram_cookie)
    async def receive_instagram_cookie_non_document(message: Message, state: FSMContext) -> None:
        if not message.from_user or not await allowed(message.from_user.id):
            await delete_sensitive_message(message)
            await state.clear()
            return
        await delete_sensitive_message(message)
        await message.answer(
            "Xavfsizlik uchun cookie qiymatini matn sifatida yubormang — "
            "uni <code>cookie.txt</code> hujjat (Document) fayli sifatida yuboring. "
            "Bekor qilish: /cancel"
        )

    @router.message(AdminFlow.broadcast_post)
    async def receive_broadcast_post(message: Message, state: FSMContext) -> None:
        if not message.from_user or not await allowed(message.from_user.id):
            await state.clear()
            return

        has_content = bool(
            message.text or message.photo or message.video or message.document
            or message.animation or message.audio or message.voice
        )
        if not has_content:
            await message.answer("Matn, rasm, video yoki hujjat yuboring.")
            return

        pending_broadcasts[message.from_user.id] = (
            message.chat.id,
            message.message_id,
        )
        await state.clear()

        if message.photo:
            kind = "Rasm"
        elif message.video:
            kind = "Video"
        elif message.document:
            kind = "Hujjat"
        elif message.animation:
            kind = "GIF/Animatsiya"
        elif message.audio or message.voice:
            kind = "Audio"
        else:
            kind = "Matn"

        preview = (message.caption or message.text or "").strip()
        preview = html.escape(preview[:500]) if preview else "(matn yo'q)"
        builder = InlineKeyboardBuilder()
        builder.button(text="✅ Barcha foydalanuvchilarga yuborish", callback_data="adm:broadcast_confirm")
        builder.button(text="❌ Bekor qilish", callback_data="adm:broadcast_cancel")
        builder.adjust(1)
        await message.answer(
            "<b>📢 Reklama preview</b>\n\n"
            f"Turi: <b>{kind}</b>\n"
            f"Matn: {preview}\n\n"
            "Tasdiqlaysizmi?",
            reply_markup=builder.as_markup(),
        )

    @router.callback_query(F.data == "adm:broadcast_cancel")
    async def cancel_broadcast(callback: CallbackQuery) -> None:
        if not await allowed(callback.from_user.id):
            await callback.answer()
            return
        pending_broadcasts.pop(callback.from_user.id, None)
        if callback.message:
            await callback.message.answer("Reklama bekor qilindi.")
        await callback.answer("Bekor qilindi.")

    @router.callback_query(F.data == "adm:broadcast_confirm")
    async def confirm_broadcast(callback: CallbackQuery) -> None:
        if not await allowed(callback.from_user.id):
            await callback.answer()
            return
        if callback.message is None:
            await callback.answer()
            return

        await callback.answer("Reklama tarqatish boshlandi.")

        async with broadcast_locks[callback.from_user.id]:
            draft = pending_broadcasts.pop(callback.from_user.id, None)
            if draft is None:
                await callback.message.answer("Reklama eskirgan yoki allaqachon yuborilmoqda.")
                return

            source_chat_id, source_message_id = draft
            user_ids = await database.get_user_ids()
            status_message = await callback.message.answer(
                f"📤 Reklama tarqatilmoqda: {len(user_ids)} foydalanuvchi."
            )

            sent = 0
            blocked = 0
            failed = 0
            for user_id in user_ids:
                try:
                    await callback.bot.copy_message(
                        chat_id=user_id,
                        from_chat_id=source_chat_id,
                        message_id=source_message_id,
                    )
                    sent += 1
                except TelegramRetryAfter as exc:
                    await asyncio.sleep(exc.retry_after)
                    try:
                        await callback.bot.copy_message(
                            chat_id=user_id,
                            from_chat_id=source_chat_id,
                            message_id=source_message_id,
                        )
                        sent += 1
                    except TelegramForbiddenError:
                        blocked += 1
                        await database.mark_blocked(user_id)
                    except TelegramAPIError:
                        failed += 1
                except TelegramForbiddenError:
                    blocked += 1
                    await database.mark_blocked(user_id)
                except TelegramAPIError as exc:
                    if "blocked" in str(exc).lower() or "deactivated" in str(exc).lower():
                        blocked += 1
                        await database.mark_blocked(user_id)
                    else:
                        failed += 1
                await asyncio.sleep(0.05)

            await status_message.edit_text(
                "<b>✅ Reklama tarqatish yakunlandi</b>\n\n"
                f"Yuborildi: <b>{sent}</b>\n"
                f"Bloklaganlar: <b>{blocked}</b>\n"
                f"Boshqa xatolar: <b>{failed}</b>"
            )
    return router
