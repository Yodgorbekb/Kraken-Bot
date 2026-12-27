import ast
import unittest
from pathlib import Path

from aiogram.methods import SendMessage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.i18n import TEXTS, TranslateMiddleware, translate


class I18nTests(unittest.IsolatedAsyncioTestCase):
    def test_every_key_exists_in_source(self):
        constants = []
        for path in Path("app").rglob("*.py"):
            if path.name != "i18n.py":
                for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                    if isinstance(node, ast.Constant) and isinstance(node.value, str):
                        constants.append(node.value)
        missing = [key for key in TEXTS if not any(key in value for value in constants)]
        self.assertEqual(missing, [])

    def test_dynamic_and_escaped_text(self):
        self.assertEqual(translate("⌛ 3 ta media Telegram'ga yuborilmoqda...", "en"), "⌛ Sending 3 media to Telegram...")
        self.assertIn("Unknown channel", translate("👤 Noma&#x27;lum kanal", "en"))
        self.assertEqual(translate("Havola tekshirilmoqda...", "uz"), "Havola tekshirilmoqda...")

    async def test_middleware_translates_text_and_buttons(self):
        class Store:
            async def get(self, user_id):
                return "ru"

        async def make_request(bot, method):
            return method

        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="✅ Obunani tekshirish", callback_data="sub:check")]])
        sent = await TranslateMiddleware(Store())(
            make_request, None, SendMessage(chat_id=5, text="Obuna talab qilinadi.", reply_markup=markup)
        )
        self.assertEqual(sent.text, "Требуется подписка.")
        self.assertEqual(sent.reply_markup.inline_keyboard[0][0].text, "✅ Проверить подписку")
