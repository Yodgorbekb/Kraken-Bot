import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.database import Database
from app.services import facebook
from app.services.facebook_cookies import (
    PAYLOAD_KEY,
    FacebookCookieError,
    FacebookCookieManager,
    parse_facebook_cookies,
)


def row(domain, name, value, expires="4102444800"):
    return f"{domain}\tTRUE\t/\tTRUE\t{expires}\t{name}\t{value}"


GOOD = "\n".join([
    row(".facebook.com", "c_user", "100012345678"),
    "#HttpOnly_" + row(".facebook.com", "xs", "SECRETXS"),
    row(".google.com", "sid", "foreign"),
]).encode()


class ParseTests(unittest.TestCase):
    def test_keeps_only_facebook(self):
        parsed = parse_facebook_cookies(GOOD)
        self.assertEqual((parsed.kept_count, parsed.dropped_count), (2, 1))
        self.assertNotIn("foreign", parsed.cleaned_netscape)

    def test_requires_session_and_rejects_expired(self):
        with self.assertRaises(FacebookCookieError):
            parse_facebook_cookies(row(".facebook.com", "c_user", "1").encode())
        with self.assertRaises(FacebookCookieError):
            parse_facebook_cookies(GOOD.replace(b"4102444800", b"1000"))


class ManagerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(Path(self.tmp.name) / "t.sqlite3")
        await self.db.connect()
        self.settings = SimpleNamespace(bot_token="1:t", session_vault_key="k", admin_ids=frozenset({7}))
        self.manager = FacebookCookieManager(self.settings, self.db)
        await self.manager.save_cookie(GOOD, uploaded_by=7)

    async def test_stored_encrypted_and_decrypted(self):
        self.assertNotIn("SECRETXS", await self.db.get_setting(PAYLOAD_KEY, ""))
        self.assertIn("SECRETXS", (await self.manager.prepare_for_download()).cookie_text)

    async def test_wrong_key_and_single_alert(self):
        self.settings.session_vault_key = "other"
        other = FacebookCookieManager(self.settings, self.db)
        self.assertIsNone((await other.prepare_for_download()).cookie_text)
        bot = SimpleNamespace(send_message=AsyncMock())
        await other.notify_if_invalid(bot)
        await other.notify_if_invalid(bot)
        self.assertEqual(bot.send_message.await_count, 1)


class DownloadTests(unittest.TestCase):
    def test_cookie_file_is_passed_then_removed(self):
        seen = []

        def fake(url, work_dir, max_bytes, cookiefile=None):
            seen.append(cookiefile)
            self.assertIn("SECRETXS", cookiefile.read_text())
            (work_dir / "a.mp4").write_bytes(b"x")
            return (work_dir / "a.mp4",)

        with tempfile.TemporaryDirectory() as root, patch.object(facebook, "_download_with_ytdlp", fake):
            media = facebook.download_facebook_media(
                "https://www.facebook.com/reel/1", Path(root), 10, GOOD.decode()
            )
            self.assertEqual(len(media.paths), 1)
        self.assertFalse(seen[0].exists())

    def test_share_link_is_resolved_and_cookie_stays_on_facebook(self):
        calls = []

        def fake_get(url, headers, **kwargs):
            calls.append((url, "Cookie" in headers))
            location = {"Location": "https://www.facebook.com/reel/55"} if "/share/" in url else {}
            return SimpleNamespace(headers=location, status_code=302 if location else 200)

        with patch.object(facebook.requests, "get", fake_get):
            final = facebook.resolve_facebook_url("https://www.facebook.com/share/r/abc/", GOOD.decode())
        self.assertEqual(final, "https://www.facebook.com/reel/55")
        self.assertTrue(all(has_cookie for _, has_cookie in calls))
