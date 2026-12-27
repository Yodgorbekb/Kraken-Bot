"""Shifrlangan Facebook cookie.txt: saqlash, tekshirish va ogohlantirish.

Instagram bilan bir xil usul: AccountVault (Fernet) bilan shifrlab bazaga yoziladi,
faqat yuklash paytida ochiladi va vaqtinchalik faylga (0600) beriladi.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any

import aiohttp

from app.config import Settings
from app.database import Database
from app.services.account_vault import AccountVault, AccountVaultError
from app.services.instagram_cookies import (
    DEFAULT_USER_AGENT,
    HTTPONLY_PREFIX,
    MAX_COOKIE_BYTES,
    NETSCAPE_HEADER,
    format_remaining,
    format_timestamp,
    mask_user_id,
)

logger = logging.getLogger(__name__)

PAYLOAD_KEY = "facebook_cookie.payload.v1"
META_KEY = "facebook_cookie.meta.v1"
CHECK_URL = "https://www.facebook.com/settings"
INVALID_STATUSES = {"expired", "challenge", "decrypt_error"}


class FacebookCookieError(RuntimeError):
    """Maxfiy qiymatlarsiz, foydalanuvchiga ko'rsatsa bo'ladigan xato."""


@dataclass(frozen=True, slots=True)
class ParsedFacebookCookies:
    cleaned_netscape: str
    kept_count: int
    dropped_count: int
    user_id_masked: str
    expires_at: int | None


@dataclass(frozen=True, slots=True)
class FacebookCookieBundle:
    cookie_text: str | None
    version: str | None


def _is_facebook_domain(domain: str) -> bool:
    cleaned = domain.strip().lower().lstrip(".")
    return cleaned == "facebook.com" or cleaned.endswith(".facebook.com")


def _rows(text: str):
    """(httponly, 7 ta ustun) juftliklarini qaytaradi."""
    for raw in text.splitlines():
        line = raw.strip("\r\n")
        httponly = line.startswith(HTTPONLY_PREFIX)
        if not line.strip() or (line.lstrip().startswith("#") and not httponly):
            continue
        yield httponly, (line[len(HTTPONLY_PREFIX):] if httponly else line).split("\t")


def parse_facebook_cookies(raw: bytes, *, now: float | None = None) -> ParsedFacebookCookies:
    if not raw:
        raise FacebookCookieError("cookie.txt fayli bo'sh.")
    if len(raw) > MAX_COOKIE_BYTES:
        raise FacebookCookieError("cookie.txt juda katta (maksimal 512 KB).")
    if b"\x00" in raw:
        raise FacebookCookieError("Fayl matnli Netscape cookie.txt emas.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise FacebookCookieError("cookie.txt UTF-8 kodlashida bo'lishi kerak.") from exc

    current = int(time.time() if now is None else now)
    kept: list[str] = []
    values: dict[str, str] = {}
    expiries: dict[str, int] = {}
    dropped = 0
    for httponly, parts in _rows(text):
        if len(parts) != 7:
            dropped += 1
            continue
        domain, sub, path, secure, expires_raw, name, value = (p.strip() for p in parts)
        sub, secure = sub.upper(), secure.upper()
        try:
            expires = max(0, int(float(expires_raw or "0")))
        except (ValueError, OverflowError):
            dropped += 1
            continue
        if (
            not _is_facebook_domain(domain)
            or sub not in {"TRUE", "FALSE"}
            or secure not in {"TRUE", "FALSE"}
            or not path.startswith("/")
            or not re.fullmatch(r"[\w.\-]+", name)
        ):
            dropped += 1
            continue
        prefix = HTTPONLY_PREFIX if httponly else ""
        kept.append("\t".join((prefix + domain.lower(), sub, path, secure, str(expires), name, value)))
        if value:
            values[name] = value
            expiries[name] = expires

    missing = [name for name in ("c_user", "xs") if not values.get(name)]
    if missing:
        raise FacebookCookieError(
            f"Majburiy cookie topilmadi: {', '.join(missing)}. "
            "Facebook'ga kirgan holda cookie.txt ni qayta eksport qiling."
        )
    limits = [expiries[name] for name in ("c_user", "xs") if expiries[name] > 0]
    expires_at = min(limits) if limits else None
    if expires_at and expires_at <= current:
        raise FacebookCookieError(
            f"Cookie muddati tugagan ({format_timestamp(expires_at)}). Yangisini eksport qiling."
        )
    return ParsedFacebookCookies(
        cleaned_netscape=NETSCAPE_HEADER + "\n" + "\n".join(kept) + "\n",
        kept_count=len(kept),
        dropped_count=dropped,
        user_id_masked=mask_user_id(values["c_user"]) or "****",
        expires_at=expires_at,
    )


def cookie_map(cookie_text: str, *, now: float | None = None) -> dict[str, str]:
    current = int(time.time() if now is None else now)
    result: dict[str, str] = {}
    for _, parts in _rows(cookie_text):
        if len(parts) != 7 or not _is_facebook_domain(parts[0]):
            continue
        expires = int(parts[4] or 0)
        if parts[6] and not (0 < expires <= current):
            result[parts[5]] = parts[6]
    return result


def render_facebook_status_html(meta: dict[str, Any]) -> str:
    if not meta.get("version"):
        return (
            "<b>Holat:</b> ⚪ Yuklanmagan\n\n"
            "Netscape formatidagi <code>cookie.txt</code> yuklang. "
            "Ochiq postlar cookie'siz ham yuklanadi."
        )
    labels = {
        "active": "🟢 Faol",
        "unverified": "🟡 Tekshirilmagan",
        "expired": "🔴 Eskirgan",
        "challenge": "🟠 Tasdiqlash (checkpoint) kerak",
        "decrypt_error": "🔴 Ochib bo'lmadi (SESSION_VAULT_KEY?)",
    }
    expires = meta.get("expires_at")
    lines = [
        f"<b>Holat:</b> {labels.get(meta.get('status'), '🟡 Noma`lum')}",
        f"<b>User ID:</b> <code>{html.escape(str(meta.get('user_id_masked')))}</code>",
        f"<b>Cookie qatorlari:</b> {int(meta.get('kept_count') or 0)}",
        "<b>Muddat:</b> "
        + (
            f"{format_timestamp(expires)} ({html.escape(format_remaining(expires))})"
            if expires
            else "brauzer sessiyasiga bog'liq"
        ),
        f"<b>Yuklangan:</b> {format_timestamp(meta.get('uploaded_at'))}",
        f"<b>Oxirgi tekshiruv:</b> {format_timestamp(meta.get('checked_at'))}",
    ]
    if meta.get("note"):
        lines.append(f"<b>Izoh:</b> {html.escape(str(meta['note']))}")
    return "\n".join(lines)


class FacebookCookieManager:
    def __init__(self, settings: Settings, database: Database) -> None:
        self.settings = settings
        self.database = database
        self.vault = AccountVault(settings.bot_token, settings.session_vault_key)
        self._lock = asyncio.Lock()

    async def get_meta(self) -> dict[str, Any]:
        try:
            meta = json.loads(await self.database.get_setting(META_KEY, "") or "{}")
        except ValueError:
            return {}
        return meta if isinstance(meta, dict) else {}

    async def _save_meta(self, meta: dict[str, Any]) -> None:
        await self.database.set_setting(META_KEY, json.dumps(meta))

    async def save_cookie(self, raw: bytes, *, uploaded_by: int) -> ParsedFacebookCookies:
        parsed = parse_facebook_cookies(raw)
        async with self._lock:
            await self.database.set_setting(PAYLOAD_KEY, self.vault.encrypt(parsed.cleaned_netscape))
            await self._save_meta(
                {
                    "version": secrets.token_hex(6),
                    "status": "unverified",
                    "user_id_masked": parsed.user_id_masked,
                    "kept_count": parsed.kept_count,
                    "expires_at": parsed.expires_at,
                    "uploaded_at": int(time.time()),
                    "uploaded_by": uploaded_by,
                }
            )
        logger.info("Facebook cookie updated: kept=%s admin_id=%s", parsed.kept_count, uploaded_by)
        return parsed

    async def delete_cookie(self) -> None:
        async with self._lock:
            await self.database.set_setting(PAYLOAD_KEY, "")
            await self._save_meta({})

    async def _set_status(self, version: str, status: str, note: str | None = None) -> dict[str, Any]:
        async with self._lock:
            meta = await self.get_meta()
            if meta.get("version") == version:
                meta.update(status=status, note=note, checked_at=int(time.time()))
                await self._save_meta(meta)
            return meta

    async def _load(self, meta: dict[str, Any]) -> str | None:
        """Shifrdan ochadi; muddati tugagan yoki ochilmasa statusni belgilaydi."""
        version = meta.get("version")
        if not version or meta.get("status") in INVALID_STATUSES:
            return None
        if meta.get("expires_at") and meta["expires_at"] <= time.time():
            await self._set_status(version, "expired", "Cookie muddati tugagan.")
            return None
        encrypted = await self.database.get_setting(PAYLOAD_KEY, "")
        if not encrypted:
            return None
        try:
            return self.vault.decrypt(encrypted)
        except AccountVaultError:
            await self._set_status(version, "decrypt_error", "SESSION_VAULT_KEY o'zgargan bo'lishi mumkin.")
            return None

    async def prepare_for_download(self) -> FacebookCookieBundle:
        meta = await self.get_meta()
        return FacebookCookieBundle(await self._load(meta), meta.get("version"))

    async def mark_success(self, version: str | None) -> None:
        if version:
            await self._set_status(version, "active")

    async def check_live(self) -> dict[str, Any]:
        meta = await self.get_meta()
        if meta.get("status") in INVALID_STATUSES - {"decrypt_error"}:
            # Admin "tekshirish" bossa, checkpoint hal qilingan bo'lishi mumkin.
            meta = await self._set_status(meta["version"], "unverified")
        text = await self._load(meta)
        if text is None:
            return await self.get_meta()
        status, note = await self._probe(cookie_map(text))
        return await self._set_status(meta["version"], status or meta.get("status", "unverified"), note)

    async def _probe(self, cookies: dict[str, str]) -> tuple[str | None, str | None]:
        """(status, izoh). Aniq bo'lmasa status None: cookie bekorga eskirgan deyilmaydi."""
        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-US,en;q=0.9",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items()),
        }
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=20),
                cookie_jar=aiohttp.DummyCookieJar(),
            ) as session:
                async with session.get(CHECK_URL, headers=headers, allow_redirects=False) as resp:
                    location = str(resp.headers.get("Location") or "").lower()
                    if "checkpoint" in location:
                        return "challenge", "Facebook akkauntni tasdiqlashni so'rayapti."
                    if "/login" in location:
                        return "expired", "Facebook login sahifasiga yo'naltirdi."
                    if resp.status == 200:
                        body = await resp.text(errors="ignore")
                        if f'"USER_ID":"{cookies.get("c_user")}"' in body:
                            return "active", None
                    return None, f"Tekshiruv aniq natija bermadi (HTTP {resp.status})."
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return None, "Tarmoq xatosi, keyinroq qayta tekshiring."

    async def notify_if_invalid(self, bot) -> None:
        """Cookie yaroqsiz bo'lsa adminlarga bir marta xabar yuboradi."""
        async with self._lock:
            meta = await self.get_meta()
            if meta.get("status") not in INVALID_STATUSES or meta.get("alerted"):
                return
            admins = await self.database.list_admins(self.settings.admin_ids)
            sent = False
            for admin_id in {int(item["user_id"]) for item in admins}:
                try:
                    await bot.send_message(
                        admin_id,
                        "🚨 <b>Facebook cookie yaroqsiz — almashtiring!</b>\n"
                        f"{html.escape(str(meta.get('note') or ''))}\n\n"
                        "/admin → 📘 Facebook'ni sozlash",
                    )
                    sent = True
                except Exception as exc:
                    logger.warning("Facebook cookie alert failed: %s", type(exc).__name__)
            if sent:
                meta["alerted"] = True
                await self._save_meta(meta)
