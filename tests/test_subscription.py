import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.database import Database
from app.services.subscription import check_user_subscription, build_subscription_keyboard


class FakeBot:
    def __init__(self, statuses):
        self.statuses = statuses

    async def get_chat_member(self, chat_id, user_id):
        status = self.statuses[str(chat_id)]
        return SimpleNamespace(status=status, is_member=status == "restricted")


class SubscriptionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "test.sqlite3")
        await self.db.connect()

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_disabled_subscription_allows_everyone(self):
        allowed, missing, error = await check_user_subscription(
            FakeBot({}),
            self.db,
            101,
        )
        self.assertTrue(allowed)
        self.assertEqual(missing, [])
        self.assertFalse(error)

    async def test_missing_membership_is_reported(self):
        await self.db.add_channel("-100123456", "Test channel", "https://t.me/test_channel")
        await self.db.set_setting("mandatory_subscription", "1")

        allowed, missing, error = await check_user_subscription(
            FakeBot({"-100123456": "left"}),
            self.db,
            101,
        )
        self.assertFalse(allowed)
        self.assertEqual(len(missing), 1)
        self.assertFalse(error)

    async def test_member_passes_subscription(self):
        await self.db.add_channel("-100123456", "Test channel", "https://t.me/test_channel")
        await self.db.set_setting("mandatory_subscription", "1")

        allowed, missing, error = await check_user_subscription(
            FakeBot({"-100123456": "member"}),
            self.db,
            101,
        )
        self.assertTrue(allowed)
        self.assertEqual(missing, [])
        self.assertFalse(error)

    async def test_subscription_keyboard_has_join_and_check_buttons(self):
        markup = build_subscription_keyboard([
            {"title": "Test channel", "invite_url": "https://t.me/test_channel"}
        ])
        buttons = [button for row in markup.inline_keyboard for button in row]
        self.assertEqual(len(buttons), 2)
        self.assertEqual(buttons[0].url, "https://t.me/test_channel")
        self.assertEqual(buttons[1].callback_data, "sub:check")


if __name__ == "__main__":
    unittest.main()
