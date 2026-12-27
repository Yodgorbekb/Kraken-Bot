from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import BotCommand, CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.i18n import LANGUAGES, LanguageStore

logger = logging.getLogger(__name__)

PROMPT = "🌐 Tilni tanlang / Выберите язык / Choose a language:"
SAVED = {"uz": "✅ Til o'zbekchaga o'zgartirildi.", "ru": "✅ Язык изменён на русский.", "en": "✅ Language changed to English."}
COMMANDS = {
    "uz": ("Botni ishga tushirish", "Yordam", "Tilni tanlash"),
    "ru": ("Запустить бота", "Помощь", "Выбрать язык"),
    "en": ("Start the bot", "Help", "Choose language"),
}


async def set_bot_commands(bot: Bot) -> None:
    try:
        for lang, texts in COMMANDS.items():
            await bot.set_my_commands(
                [BotCommand(command=c, description=d) for c, d in zip(("start", "help", "lang"), texts)],
                language_code=None if lang == "uz" else lang,
            )
    except Exception as exc:
        logger.warning("Could not set bot commands: %s", type(exc).__name__)


def register_language_router(store: LanguageStore) -> Router:
    router = Router(name="language")

    @router.message(Command("lang"))
    async def choose(message: Message) -> None:
        builder = InlineKeyboardBuilder()
        for code, label in LANGUAGES.items():
            builder.button(text=label, callback_data=f"lang:{code}")
        builder.adjust(1)
        await message.answer(PROMPT, reply_markup=builder.as_markup())

    @router.callback_query(F.data.startswith("lang:"))
    async def save(callback: CallbackQuery) -> None:
        lang = callback.data.split(":", 1)[1]
        if lang not in LANGUAGES:
            await callback.answer()
            return
        await store.set(callback.from_user.id, lang)
        await callback.answer()
        if isinstance(callback.message, Message):
            await callback.message.edit_text(SAVED[lang])

    return router
