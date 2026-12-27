import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from app.config import Settings
from app.database import Database
from app.handlers.admin import _home_keyboard, _management_keyboard, build_admin_router
from app.services.download_queue import DownloadQueue
from app.services.userbot_delivery import UserbotDelivery


class AdminRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_cwd = os.getcwd()
        self.settings = replace(
            Settings.from_env(),
            bot_token="test-bot-token",
            session_vault_key="test-session-vault-key",
        )
        self.database = Database(Path(self.tmp.name) / "admin.sqlite3")
        await self.database.connect()
        self.userbot = UserbotDelivery(self.settings, self.database)
        self.queue = DownloadQueue(
            workers=1,
            download_dir=Path(self.tmp.name),
            min_free_disk_mb=0,
        )
        self.router = build_admin_router(
            self.settings,
            self.database,
            self.userbot,
            self.queue,
        )

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_broadcast_callbacks_are_not_captured_by_generic_admin_callback(self):
        cases = {
            "adm:broadcast_confirm": 2,
            "adm:broadcast_cancel": 1,
        }
        for callback_data, expected_index in cases.items():
            matches = []
            for index, handler in enumerate(self.router.callback_query.handlers):
                matched, _ = await handler.check(SimpleNamespace(data=callback_data))
                if matched:
                    matches.append(index)
            self.assertEqual(matches, [expected_index])

    async def test_home_keyboard_includes_both_account_integration_sections(self):
        markup = _home_keyboard()
        labels = [
            button.text
            for row in markup.inline_keyboard
            for button in row
        ]
        self.assertIn("🤖 Telegram Userbot", labels)
        self.assertIn("📸 Instagram public downloader", labels)

    async def test_management_keyboard_hides_admin_creation_for_non_owner(self):
        markup = _management_keyboard(False)
        labels = [
            button.text
            for row in markup.inline_keyboard
            for button in row
        ]
        self.assertNotIn("➕ Admin qo'shish", labels)
        self.assertIn("📋 Adminlar ro'yxati", labels)

    async def test_admin_add_button_is_available_for_owner_keyboard(self):
        markup = _management_keyboard(True)
        labels = [
            button.text
            for row in markup.inline_keyboard
            for button in row
        ]
        self.assertIn("➕ Admin qo'shish", labels)


if __name__ == "__main__":
    unittest.main()
