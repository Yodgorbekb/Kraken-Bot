import os
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path

from telethon.crypto import AuthKey
from telethon.sessions import SQLiteSession, StringSession

from app.services.userbot_delivery import UserbotDelivery


class TelegramSessionMigrationTests(unittest.TestCase):
    def test_existing_sqlite_session_can_be_exported_to_string_session(self):
        with tempfile.TemporaryDirectory() as temp:
            session = SQLiteSession(str(Path(temp) / "legacy-session"))
            session.set_dc(2, "149.154.167.50", 443)
            session.auth_key = AuthKey(os.urandom(256))
            encoded = StringSession.save(session)
            session.close()

        restored = StringSession(encoded)
        self.assertEqual(restored.dc_id, 2)
        self.assertEqual(restored.server_address, "149.154.167.50")
        self.assertEqual(restored.port, 443)
        self.assertIsNotNone(restored.auth_key)


class LegacySessionCleanupTests(unittest.TestCase):
    def test_legacy_sqlite_session_and_sidecars_are_removed_after_migration(self):
        with tempfile.TemporaryDirectory() as temp:
            session_base = Path(temp) / "telegram-userbot"
            paths = (
                Path(str(session_base) + ".session"),
                Path(str(session_base) + ".session-wal"),
                Path(str(session_base) + ".session-shm"),
            )
            for path in paths:
                path.write_bytes(b"legacy-session-data")

            settings = SimpleNamespace(
                bot_token="test-bot-token",
                session_vault_key="stable-test-key",
                userbot_session=str(session_base),
                userbot_api_id=12345,
                userbot_api_hash="test-api-hash",
                userbot_max_file_mb=100,
                userbot_enabled=True,
            )
            database = SimpleNamespace()
            userbot = UserbotDelivery(settings, database)
            userbot._remove_legacy_session_files()

            self.assertTrue(all(not path.exists() for path in paths))


if __name__ == "__main__":
    unittest.main()
