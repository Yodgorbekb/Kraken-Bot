"""Shifrlangan YouTube cookie.txt (Instagram/Facebook bilan bir xil usul).

AccountVault bilan shifrlab bazaga yoziladi, faqat yuklash paytida ochiladi va
0600 vaqtinchalik faylga beriladi, so'ng o'chiriladi.
"""
from __future__ import annotations

import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

from app.config import Settings
from app.database import Database
from app.services.account_vault import AccountVault, AccountVaultError
from app.services.instagram_cookies import (
    HTTPONLY_PREFIX,
    MAX_COOKIE_BYTES,
    NETSCAPE_HEADER,
    ephemeral_cookie_file,
    format_timestamp,
)

logger = logging.getLogger(__name__)

PAYLOAD_KEY = "youtube_cookie.payload.v1"
META_KEY = "youtube_cookie.meta.v1"
DOMAINS = ("youtube.com", "google.com")
LOGIN_NAMES = {"SID", "__Secure-1PSID", "__Secure-3PSID", "LOGIN_INFO"}


class YouTubeCookieError(RuntimeError):
    """Maxfiy qiymatlarsiz xato matni."""


def parse_youtube_cookies(raw: bytes) -> tuple[str, int]:
    if not raw:
        raise YouTubeCookieError("cookie.txt fayli bo'sh.")
    if len(raw) > MAX_COOKIE_BYTES:
        raise YouTubeCookieError("cookie.txt juda katta (maksimal 512 KB).")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise YouTubeCookieError("cookie.txt UTF-8 kodlashida bo'lishi kerak.") from exc

    kept, names = [], set()
    for line in text.splitlines():
        line = line.strip("\r\n")
        httponly = line.startswith(HTTPONLY_PREFIX)
        if not line.strip() or (line.startswith("#") and not httponly):
            continue
        parts = (line[len(HTTPONLY_PREFIX):] if httponly else line).split("\t")
        if len(parts) != 7:
            continue
        domain = parts[0].lower().lstrip(".")
        if not any(domain == d or domain.endswith("." + d) for d in DOMAINS):
            continue
        kept.append(line)
        if parts[6]:
            names.add(parts[5])
    if not names & LOGIN_NAMES:
        raise YouTubeCookieError(
            "Login cookie topilmadi. YouTube'ga kirgan holda cookie.txt ni qayta eksport qiling."
        )
    return NETSCAPE_HEADER + "\n" + "\n".join(kept) + "\n", len(kept)


class YouTubeCookieManager:
    def __init__(self, settings: Settings, database: Database) -> None:
        self.settings = settings
        self.database = database
        self.vault = AccountVault(settings.bot_token, settings.session_vault_key)

    async def get_meta(self) -> dict:
        try:
            meta = json.loads(await self.database.get_setting(META_KEY, "") or "{}")
        except ValueError:
            return {}
        return meta if isinstance(meta, dict) else {}

    async def save_cookie(self, raw: bytes) -> int:
        text, count = parse_youtube_cookies(raw)
        await self.database.set_setting(PAYLOAD_KEY, self.vault.encrypt(text))
        await self.database.set_setting(
            META_KEY, json.dumps({"kept": count, "uploaded_at": int(time.time())})
        )
        return count

    async def delete_cookie(self) -> None:
        await self.database.set_setting(PAYLOAD_KEY, "")
        await self.database.set_setting(META_KEY, "")

    async def status_html(self) -> str:
        meta = await self.get_meta()
        if not meta:
            return (
                "<b>Holat:</b> ⚪ Yuklanmagan\n\nNetscape formatidagi <code>cookie.txt</code> yuklang."
            )
        return (
            "<b>Holat:</b> 🟢 Saqlangan\n"
            f"<b>Cookie qatorlari:</b> {int(meta.get('kept') or 0)}\n"
            f"<b>Yuklangan:</b> {format_timestamp(meta.get('uploaded_at'))}\n\n"
            "<i>Yaroqliligi YouTube'dan video yuklab tekshiriladi.</i>"
        )

    @asynccontextmanager
    async def cookiefile(self):
        """Ochilgan cookie faylining yo'li yoki None."""
        encrypted = await self.database.get_setting(PAYLOAD_KEY, "")
        text = None
        if encrypted:
            try:
                text = self.vault.decrypt(encrypted)
            except AccountVaultError:
                logger.error("YouTube cookie decryption failed (SESSION_VAULT_KEY?).")
        if not text:
            yield None
            return
        with ephemeral_cookie_file(text, Path(self.settings.download_dir)) as path:
            yield path
