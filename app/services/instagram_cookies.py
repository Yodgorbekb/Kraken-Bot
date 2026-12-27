from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
import secrets
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator

from app.config import Settings
from app.database import Database
from app.services.account_vault import AccountVault, AccountVaultError

if TYPE_CHECKING:
    from aiogram import Bot

logger = logging.getLogger(__name__)

COOKIE_PAYLOAD_KEY = "instagram_cookie.payload.v1"
COOKIE_META_KEY = "instagram_cookie.meta.v1"
MAX_COOKIE_BYTES = 512 * 1024
COOKIE_TEMP_PREFIX = "tortibol-cookie-"
LIVE_CHECK_THROTTLE_SECONDS = 60

TASHKENT_TZ = timezone(timedelta(hours=5))
INSTAGRAM_WEB_APP_ID = "936619743392459"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

HTTPONLY_PREFIX = "#HttpOnly_"
NETSCAPE_HEADER = "# Netscape HTTP Cookie File"
IMPORTANT_KEYS = ("sessionid", "csrftoken", "ds_user_id")
_COOKIE_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")


class InstagramCookieError(RuntimeError):
    """Safe, secret-free error for cookie validation/upload operations."""


@dataclass(frozen=True, slots=True)
class ParsedInstagramCookies:
    cleaned_netscape: str
    kept_count: int
    dropped_foreign_count: int
    dropped_invalid_count: int
    has_sessionid: bool
    has_csrftoken: bool
    has_ds_user_id: bool
    ds_user_id_masked: str | None
    sessionid_expires_at: int | None


@dataclass(frozen=True, slots=True)
class CookieDownloadBundle:
    cookie_text: str | None
    cookie_version: str | None
    status: str
    expired_now: bool = False
    expired_reason: str | None = None


def mask_user_id(raw_value: str | None) -> str | None:
    if not raw_value:
        return None
    value = raw_value.strip()
    if not value:
        return None
    if len(value) <= 4:
        return "****"
    return f"{value[:2]}{'*' * min(6, len(value) - 4)}{value[-2:]}"


def _is_instagram_domain(domain: str) -> bool:
    cleaned = domain.strip().lower().lstrip(".")
    return cleaned == "instagram.com" or cleaned.endswith(".instagram.com")


def _domain_matches_host(cookie_domain: str, host: str) -> bool:
    host_l = host.lower()
    raw = cookie_domain.strip().lower()
    if raw.startswith("."):
        base = raw[1:]
        return host_l == base or host_l.endswith("." + base)
    return host_l == raw or host_l == f"www.{raw}"


def parse_and_filter_instagram_cookies(
    raw_bytes: bytes,
    *,
    now: float | None = None,
) -> ParsedInstagramCookies:
    """Validate Netscape cookie.txt bytes and keep only instagram.com entries."""
    if not raw_bytes:
        raise InstagramCookieError("cookie.txt fayli bo'sh.")
    if len(raw_bytes) > MAX_COOKIE_BYTES:
        raise InstagramCookieError(
            "cookie.txt fayli juda katta (maksimal 512 KB ruxsat etiladi)."
        )
    if b"\x00" in raw_bytes:
        raise InstagramCookieError("Fayl matnli Netscape cookie.txt formatida emas.")

    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InstagramCookieError(
            "cookie.txt fayli UTF-8 matn kodlashida bo'lishi kerak."
        ) from exc

    current_ts = int(time.time() if now is None else now)
    kept_lines: list[str] = []
    dropped_foreign = 0
    dropped_invalid = 0

    found_keys: dict[str, str] = {}
    sessionid_expires_candidates: list[int] = []

    for raw_line in text.splitlines():
        line = raw_line.strip("\r\n")
        if not line or not line.strip():
            continue

        is_httponly = line.startswith(HTTPONLY_PREFIX)
        if line.lstrip().startswith("#") and not is_httponly:
            continue

        body = line[len(HTTPONLY_PREFIX):] if is_httponly else line
        parts = body.split("\t")
        if len(parts) != 7:
            dropped_invalid += 1
            continue

        domain, include_sub, path, secure, expires_raw, name, value = parts
        domain = domain.strip().lower()
        include_sub = include_sub.strip().upper()
        path = path.strip() or "/"
        secure = secure.strip().upper()
        name = name.strip()
        value = value.strip()

        if not domain or not path.startswith("/"):
            dropped_invalid += 1
            continue
        if not _is_instagram_domain(domain):
            dropped_foreign += 1
            continue
        if include_sub not in {"TRUE", "FALSE"} or secure not in {"TRUE", "FALSE"}:
            dropped_invalid += 1
            continue
        if not name or not _COOKIE_NAME_RE.match(name):
            dropped_invalid += 1
            continue
        if any(ch in value for ch in ("\r", "\n", "\x00", "\t")):
            dropped_invalid += 1
            continue

        try:
            expires = max(0, int(float(expires_raw.strip() or "0")))
        except ValueError:
            dropped_invalid += 1
            continue

        # Normalize domain prefix consistency with MozillaCookieJar rules.
        prefix = HTTPONLY_PREFIX if is_httponly else ""
        normalized_line = (
            f"{prefix}{domain}\t{include_sub}\t{path}\t{secure}\t{expires}\t{name}\t{value}"
        )
        kept_lines.append(normalized_line)

        if value:
            found_keys[name] = value
            if name == "sessionid":
                sessionid_expires_candidates.append(expires)

    if not kept_lines:
        raise InstagramCookieError(
            "Faylda instagram.com domeniga tegishli yaroqli Netscape cookie qatorlari topilmadi."
        )

    has_sessionid = bool(found_keys.get("sessionid"))
    if not has_sessionid:
        raise InstagramCookieError(
            "cookie.txt ichida majburiy 'sessionid' cookie qiymati topilmadi. "
            "Instagram'ga brauzerda kirgan holda cookie.txt ni qayta eksport qiling."
        )

    # Prefer the longest expiry if multiple sessionid rows exist (0 = session cookie).
    sessionid_expires_at: int | None = None
    if sessionid_expires_candidates:
        if any(exp == 0 for exp in sessionid_expires_candidates):
            # If any non-zero expiry exists, prefer the latest non-zero expiry.
            non_zero = [exp for exp in sessionid_expires_candidates if exp > 0]
            sessionid_expires_at = max(non_zero) if non_zero else None
        else:
            sessionid_expires_at = max(sessionid_expires_candidates)

    if sessionid_expires_at is not None and 0 < sessionid_expires_at <= current_ts:
        expired_str = format_timestamp(sessionid_expires_at)
        raise InstagramCookieError(
            f"Yuklangan cookie.txt dagi sessionid muddati allaqachon tugagan ({expired_str}). "
            "Instagram'ga qayta kirib, yangi cookie.txt eksport qiling."
        )

    cleaned = NETSCAPE_HEADER + "\n" + "\n".join(kept_lines) + "\n"
    return ParsedInstagramCookies(
        cleaned_netscape=cleaned,
        kept_count=len(kept_lines),
        dropped_foreign_count=dropped_foreign,
        dropped_invalid_count=dropped_invalid,
        has_sessionid=has_sessionid,
        has_csrftoken=bool(found_keys.get("csrftoken")),
        has_ds_user_id=bool(found_keys.get("ds_user_id")),
        ds_user_id_masked=mask_user_id(found_keys.get("ds_user_id")),
        sessionid_expires_at=sessionid_expires_at,
    )


def parse_cookie_map(
    cookie_text: str,
    *,
    host: str = "www.instagram.com",
    path: str = "/",
    now: float | None = None,
) -> dict[str, str]:
    """Extract active name->value cookie pairs for an in-memory HTTP request."""
    current_ts = int(time.time() if now is None else now)
    cookies: dict[str, str] = {}
    for raw_line in cookie_text.splitlines():
        line = raw_line.strip("\r\n")
        if not line:
            continue
        is_httponly = line.startswith(HTTPONLY_PREFIX)
        if line.lstrip().startswith("#") and not is_httponly:
            continue
        body = line[len(HTTPONLY_PREFIX):] if is_httponly else line
        parts = body.split("\t")
        if len(parts) != 7:
            continue
        domain, _, cookie_path, _, expires_raw, name, value = parts
        if not _is_instagram_domain(domain) or not _domain_matches_host(domain, host):
            continue
        if cookie_path and not path.startswith(cookie_path):
            continue
        try:
            expires = int(float(expires_raw.strip() or "0"))
        except ValueError:
            continue
        if expires > 0 and expires <= current_ts:
            continue
        if name and value:
            cookies[name] = value
    return cookies


def build_cookie_header(
    cookie_text: str,
    *,
    host: str = "www.instagram.com",
    path: str = "/",
    now: float | None = None,
) -> tuple[str, dict[str, str]]:
    cookies = parse_cookie_map(cookie_text, host=host, path=path, now=now)
    header = "; ".join(f"{name}={value}" for name, value in cookies.items())
    return header, cookies


def _secure_temp_dir(fallback_dir: Path) -> Path:
    shm = Path("/dev/shm")
    if shm.is_dir() and os.access(shm, os.W_OK):
        return shm
    fallback_dir.mkdir(parents=True, exist_ok=True)
    return fallback_dir


def _wipe_and_unlink(path: Path) -> None:
    try:
        if path.exists() and path.is_file():
            size = path.stat().st_size
            if size > 0:
                with path.open("r+b") as handle:
                    handle.write(b"\x00" * size)
                    handle.flush()
                    try:
                        os.fsync(handle.fileno())
                    except OSError:
                        pass
    except OSError:
        pass
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not delete ephemeral cookie file: %s", path.name)


@contextmanager
def ephemeral_cookie_file(plaintext: str, fallback_dir: Path) -> Iterator[Path]:
    """Write decrypted cookies to a 0600 RAM-backed temp file, then zero-wipe & delete."""
    target_dir = _secure_temp_dir(fallback_dir)
    fd, raw_path = tempfile.mkstemp(
        prefix=COOKIE_TEMP_PREFIX,
        suffix=".txt",
        dir=target_dir,
    )
    path = Path(raw_path)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(plaintext)
            handle.flush()
        yield path
    finally:
        _wipe_and_unlink(path)


def cleanup_stale_cookie_files(fallback_dir: Path) -> int:
    """Remove orphaned ephemeral cookie files left after an unexpected crash."""
    removed = 0
    candidate_dirs = [Path("/dev/shm"), fallback_dir]
    seen: set[Path] = set()
    for base in candidate_dirs:
        try:
            resolved = base.resolve()
        except OSError:
            continue
        if resolved in seen or not base.is_dir():
            continue
        seen.add(resolved)
        try:
            for item in base.glob(f"{COOKIE_TEMP_PREFIX}*.txt"):
                if item.is_file():
                    _wipe_and_unlink(item)
                    removed += 1
        except OSError:
            continue
    return removed


def format_timestamp(ts: int | float | None) -> str:
    if not ts:
        return "—"
    dt = datetime.fromtimestamp(float(ts), tz=TASHKENT_TZ)
    return dt.strftime("%Y-%m-%d %H:%M (+05)")


def format_remaining(expires_at: int | None, *, now: float | None = None) -> str:
    if expires_at is None or expires_at <= 0:
        return "Session cookie (brauzer sessiyasiga bog'liq)"
    current = int(time.time() if now is None else now)
    delta = expires_at - current
    if delta <= 0:
        return "muddati tugagan"
    days, rem = divmod(delta, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days > 0:
        return f"{days} kun {hours} soat qoldi"
    if hours > 0:
        return f"{hours} soat {minutes} daqiqa qoldi"
    return f"{max(1, minutes)} daqiqa qoldi"


def redact_cookie_secrets(text: str) -> str:
    """Strip cookie values from logs or diagnostic snippets."""
    if not text:
        return ""
    redacted = re.sub(
        r"""(?i)\b(sessionid|csrftoken|ds_user_id|mid|rur|ig_did|shbid|shbts|datr)\s*[=:]\s*[^\s;,'"]+""",
        r"\1=[REDACTED]",
        text,
    )
    redacted = re.sub(r"(?i)(cookie\s*:\s*)[^\r\n]+", r"\1[REDACTED]", redacted)
    return redacted


def _default_meta() -> dict[str, Any]:
    return {
        "version": None,
        "status": "missing",
        "username": None,
        "ds_user_id_masked": None,
        "has_sessionid": False,
        "has_csrftoken": False,
        "has_ds_user_id": False,
        "kept_count": 0,
        "dropped_foreign_count": 0,
        "expires_at": None,
        "uploaded_at": None,
        "uploaded_by": None,
        "last_checked_at": None,
        "last_success_at": None,
        "last_error": None,
        "alert_sent_for_version": None,
    }


def render_cookie_status_html(meta: dict[str, Any], *, now: float | None = None) -> str:
    status = str(meta.get("status") or "missing")
    status_labels = {
        "active": "🟢 Faol (akkauntga kirilgan)",
        "expired": "🔴 Eskirgan — almashtiring!",
        "challenge": "🟠 Challenge / tasdiqlash kerak",
        "rate_limited": "🟡 Vaqtinchalik cheklov (429)",
        "unverified": "🟡 Yuklangan, tekshirilmagan",
        "decrypt_error": "🔴 Ochib bo'lmadi (SESSION_VAULT_KEY?)",
        "missing": "⚪ Yuklanmagan",
    }
    label = status_labels.get(status, f"🟡 {html.escape(status)}")

    if status == "missing" and not meta.get("version"):
        return (
            f"<b>Holat:</b> {label}\n"
            "<b>Akkaunt:</b> ulanmagan\n\n"
            "Instagram yuklash barqaror ishlashi uchun brauzerdan eksport qilingan "
            "Netscape <code>cookie.txt</code> faylini shu bo'limdan yuklang.\n\n"
            "<i>Xavfsizlik: cookie bazada AccountVault (Fernet) bilan shifrlanib saqlanadi; "
            "yuklash paytida faqat vaqtinchalik RAM faylga (0600) ochiladi va tugashi bilan "
            "nol bilan ustidan yozilib o'chiriladi.</i>"
        )

    username_raw = meta.get("username")
    account_str = f"@{html.escape(str(username_raw))}" if username_raw else "aniqlanmadi"
    user_id_str = html.escape(str(meta.get("ds_user_id_masked") or "—"))

    def flag(key: str) -> str:
        return "✅" if meta.get(key) else "❌"

    expires_at = meta.get("expires_at")
    if expires_at:
        expiry_line = (
            f"{format_timestamp(int(expires_at))} "
            f"({html.escape(format_remaining(int(expires_at), now=now))})"
        )
    else:
        expiry_line = "Session cookie (brauzer sessiyasiga bog'liq)"

    uploaded_by = meta.get("uploaded_by")
    uploaded_line = format_timestamp(meta.get("uploaded_at"))
    if uploaded_by:
        uploaded_line += f" (admin: <code>{int(uploaded_by)}</code>)"

    lines = [
        f"<b>Holat:</b> {label}",
        f"<b>Akkaunt:</b> {account_str}",
        f"<b>User ID (maskalangan):</b> <code>{user_id_str}</code>",
        (
            f"<b>Kalitlar:</b> sessionid {flag('has_sessionid')} | "
            f"csrftoken {flag('has_csrftoken')} | ds_user_id {flag('has_ds_user_id')}"
        ),
        f"<b>Saqlangan cookie qatorlari:</b> {int(meta.get('kept_count') or 0)}",
        f"<b>Amal qilish muddati:</b> {expiry_line}",
        f"<b>Yuklangan:</b> {uploaded_line}",
        f"<b>Oxirgi tekshiruv:</b> {format_timestamp(meta.get('last_checked_at'))}",
    ]
    if meta.get("last_success_at"):
        lines.append(f"<b>Oxirgi muvaffaqiyatli yuklash:</b> {format_timestamp(meta.get('last_success_at'))}")
    if meta.get("last_error"):
        safe_err = html.escape(redact_cookie_secrets(str(meta["last_error"]))[:260])
        lines.append(f"<b>Oxirgi xato:</b> {safe_err}")
    if status in {"expired", "challenge"}:
        sent = meta.get("alert_sent_for_version") == meta.get("version")
        lines.append(
            f"<b>Admin ogohlantirishi:</b> {'✅ yuborilgan' if sent else '⏳ yuborilmagan'}"
        )

    lines.append("")
    lines.append(
        "<i>Xavfsizlik: bazada Fernet (AccountVault) bilan shifrlangan. "
        "Begona sayt cookie'lari tashlab yuboriladi. Yuklash paytida faqat RAM (0600) "
        "vaqtinchalik faylda ishlatilib, darhol nol bilan o'chiriladi.</i>"
    )
    return "\n".join(lines)


class InstagramCookieManager:
    """Stores encrypted Instagram cookie.txt, checks status, and alerts admins on expiry."""

    def __init__(self, settings: Settings, database: Database) -> None:
        self.settings = settings
        self.database = database
        self.vault = AccountVault(settings.bot_token, settings.session_vault_key)
        self._meta_lock = asyncio.Lock()
        self._alert_lock = asyncio.Lock()
        self._check_lock = asyncio.Lock()

    async def get_meta(self) -> dict[str, Any]:
        raw = await self.database.get_setting(COOKIE_META_KEY, "")
        meta = _default_meta()
        if raw:
            try:
                loaded = json.loads(raw)
                if isinstance(loaded, dict):
                    meta.update(loaded)
            except ValueError:
                pass
        return meta

    async def _save_meta(self, meta: dict[str, Any]) -> None:
        await self.database.set_setting(
            COOKIE_META_KEY,
            json.dumps(meta, ensure_ascii=False, separators=(",", ":")),
        )

    async def _load_plaintext(self) -> str | None:
        encrypted = await self.database.get_setting(COOKIE_PAYLOAD_KEY, "")
        if not encrypted:
            return None
        return self.vault.decrypt(encrypted)

    async def save_cookie(
        self,
        raw_bytes: bytes,
        *,
        uploaded_by: int,
    ) -> tuple[ParsedInstagramCookies, dict[str, Any]]:
        parsed = parse_and_filter_instagram_cookies(raw_bytes)
        encrypted = self.vault.encrypt(parsed.cleaned_netscape)
        version = secrets.token_hex(6)
        now_ts = int(time.time())

        async with self._meta_lock:
            meta = _default_meta()
            meta.update(
                {
                    "version": version,
                    "status": "unverified",
                    "username": None,
                    "ds_user_id_masked": parsed.ds_user_id_masked,
                    "has_sessionid": parsed.has_sessionid,
                    "has_csrftoken": parsed.has_csrftoken,
                    "has_ds_user_id": parsed.has_ds_user_id,
                    "kept_count": parsed.kept_count,
                    "dropped_foreign_count": parsed.dropped_foreign_count,
                    "expires_at": parsed.sessionid_expires_at,
                    "uploaded_at": now_ts,
                    "uploaded_by": int(uploaded_by),
                    "last_checked_at": None,
                    "last_success_at": None,
                    "last_error": None,
                    "alert_sent_for_version": None,
                }
            )
            await self.database.set_setting(COOKIE_PAYLOAD_KEY, encrypted)
            await self._save_meta(meta)

        logger.info(
            "Instagram cookie updated: version=%s kept=%s dropped_foreign=%s admin_id=%s",
            version,
            parsed.kept_count,
            parsed.dropped_foreign_count,
            uploaded_by,
        )
        return parsed, meta

    async def delete_cookie(self) -> None:
        async with self._meta_lock:
            await self.database.set_setting(COOKIE_PAYLOAD_KEY, "")
            await self._save_meta(_default_meta())
        logger.info("Instagram cookie deleted by admin.")

    async def record_download_success(self, cookie_version: str | None) -> None:
        if not cookie_version:
            return
        async with self._meta_lock:
            meta = await self.get_meta()
            if meta.get("version") != cookie_version:
                return
            meta["last_success_at"] = int(time.time())
            if meta.get("status") in {"unverified", "rate_limited"}:
                meta["status"] = "active"
                meta["last_error"] = None
            await self._save_meta(meta)

    async def prepare_for_download(self) -> CookieDownloadBundle:
        """Return decrypted cookie text for ephemeral use, or detect local expiry."""
        async with self._meta_lock:
            meta = await self.get_meta()
            version = meta.get("version")
            if not version:
                return CookieDownloadBundle(None, None, "missing")

            expires_at = meta.get("expires_at")
            now_ts = int(time.time())
            if expires_at and 0 < int(expires_at) <= now_ts:
                was_already_expired = meta.get("status") == "expired"
                meta["status"] = "expired"
                meta["last_checked_at"] = now_ts
                meta["last_error"] = f"sessionid amal qilish muddati tugagan ({format_timestamp(int(expires_at))})."
                await self._save_meta(meta)
                return CookieDownloadBundle(
                    None,
                    str(version),
                    "expired",
                    expired_now=not was_already_expired
                    or meta.get("alert_sent_for_version") != version,
                    expired_reason=meta["last_error"],
                )

            if meta.get("status") in {"expired", "challenge", "decrypt_error"}:
                return CookieDownloadBundle(None, str(version), str(meta["status"]))

        try:
            plaintext = await self._load_plaintext()
        except AccountVaultError as exc:
            async with self._meta_lock:
                meta = await self.get_meta()
                if meta.get("version") == version:
                    meta["status"] = "decrypt_error"
                    meta["last_checked_at"] = int(time.time())
                    meta["last_error"] = str(exc)[:240]
                    await self._save_meta(meta)
            logger.error("Instagram cookie decryption failed.")
            return CookieDownloadBundle(
                None,
                str(version),
                "decrypt_error",
                expired_now=True,
                expired_reason=str(exc),
            )

        if not plaintext:
            return CookieDownloadBundle(None, None, "missing")

        return CookieDownloadBundle(plaintext, str(version), str(meta.get("status") or "unverified"))

    async def check_live(self, *, respect_throttle: bool = False) -> dict[str, Any]:
        """Check Instagram cookie validity purely in memory (no temp file)."""
        async with self._check_lock:
            meta = await self.get_meta()
            version = meta.get("version")
            if not version:
                return meta

            now_ts = int(time.time())
            if respect_throttle:
                last_checked = int(meta.get("last_checked_at") or 0)
                if last_checked and now_ts - last_checked < LIVE_CHECK_THROTTLE_SECONDS:
                    return meta

            expires_at = meta.get("expires_at")
            if expires_at and 0 < int(expires_at) <= now_ts:
                async with self._meta_lock:
                    meta = await self.get_meta()
                    meta["status"] = "expired"
                    meta["last_checked_at"] = now_ts
                    meta["last_error"] = f"sessionid amal qilish muddati tugagan ({format_timestamp(int(expires_at))})."
                    await self._save_meta(meta)
                    return meta

            try:
                plaintext = await self._load_plaintext()
            except AccountVaultError as exc:
                async with self._meta_lock:
                    meta = await self.get_meta()
                    meta["status"] = "decrypt_error"
                    meta["last_checked_at"] = now_ts
                    meta["last_error"] = str(exc)[:240]
                    await self._save_meta(meta)
                    return meta

            if not plaintext:
                async with self._meta_lock:
                    meta = _default_meta()
                    await self._save_meta(meta)
                    return meta

            cookie_header, cookies = build_cookie_header(plaintext, now=now_ts)
            if "sessionid" not in cookies:
                async with self._meta_lock:
                    meta = await self.get_meta()
                    meta["status"] = "expired"
                    meta["last_checked_at"] = now_ts
                    meta["last_error"] = "sessionid muddati tugagan yoki topilmadi."
                    await self._save_meta(meta)
                    return meta

            status, username, error_text = await self._probe_instagram(cookie_header, cookies)
            async with self._meta_lock:
                meta = await self.get_meta()
                if meta.get("version") != version:
                    return meta
                meta["last_checked_at"] = int(time.time())
                if status is not None:
                    meta["status"] = status
                if username:
                    meta["username"] = username
                meta["last_error"] = error_text
                await self._save_meta(meta)
                return meta

    async def _probe_instagram(
        self,
        cookie_header: str,
        cookies: dict[str, str],
    ) -> tuple[str | None, str | None, str | None]:
        """Hit lightweight Instagram account endpoints with in-memory Cookie header."""
        import aiohttp

        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "X-IG-App-ID": INSTAGRAM_WEB_APP_ID,
            "X-ASBD-ID": "129477",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": "https://www.instagram.com/accounts/edit/",
            "Cookie": cookie_header,
        }
        if cookies.get("csrftoken"):
            headers["X-CSRFToken"] = cookies["csrftoken"]

        timeout = aiohttp.ClientTimeout(total=15, connect=8)
        try:
            async with aiohttp.ClientSession(
                timeout=timeout,
                cookie_jar=aiohttp.DummyCookieJar(),
            ) as session:
                api_url = "https://www.instagram.com/api/v1/accounts/current_user/?edit=true"
                async with session.get(api_url, headers=headers, allow_redirects=False) as resp:
                    location = str(resp.headers.get("Location") or "").lower()
                    if resp.status in {301, 302, 303, 307, 308}:
                        if "challenge" in location or "checkpoint" in location:
                            return "challenge", None, "Instagram akkauntda tasdiqlash (challenge/checkpoint) talab qildi."
                        if "login" in location:
                            return "expired", None, "Instagram login sahifasiga yo'naltirdi — cookie eskirgan."
                        return None, None, f"Kutilmagan redirect (HTTP {resp.status})."

                    if resp.status == 429:
                        return "rate_limited", None, "Instagram vaqtincha so'rovlarni chekladi (429)."

                    raw_text = await resp.text()
                    lowered = raw_text.lower()
                    try:
                        payload = json.loads(raw_text)
                    except ValueError:
                        payload = None

                    if isinstance(payload, dict):
                        message = str(payload.get("message") or "").lower()
                        error_type = str(payload.get("error_type") or "").lower()
                        combined = f"{message} {error_type}"
                        if "challenge_required" in combined or "checkpoint_required" in combined:
                            return "challenge", None, "Instagram challenge/checkpoint tasdiqlashini talab qildi."
                        if (
                            "login_required" in combined
                            or "not logged in" in combined
                            or "user not logged in" in combined
                            or payload.get("require_login") is True
                        ):
                            return "expired", None, "Instagram login_required qaytardi — cookie eskirgan."
                        if resp.status == 200 and payload.get("status") == "ok" and isinstance(payload.get("user"), dict):
                            uname = str(payload["user"].get("username") or "").strip() or None
                            return "active", uname, None

                    if resp.status == 401:
                        return "expired", None, "Instagram HTTP 401 qaytardi — cookie eskirgan."
                    if "challenge_required" in lowered or "checkpoint_required" in lowered:
                        return "challenge", None, "Instagram challenge/checkpoint tasdiqlashini talab qildi."
                    if "login_required" in lowered or "not logged in" in lowered:
                        return "expired", None, "Instagram login talab qildi — cookie eskirgan."

                # Fallback check: /accounts/edit/ redirect behavior.
                html_headers = dict(headers)
                html_headers["Accept"] = "text/html,application/xhtml+xml"
                html_headers.pop("X-Requested-With", None)
                async with session.get(
                    "https://www.instagram.com/accounts/edit/",
                    headers=html_headers,
                    allow_redirects=False,
                ) as resp2:
                    location2 = str(resp2.headers.get("Location") or "").lower()
                    if resp2.status in {301, 302, 303, 307, 308}:
                        if "challenge" in location2 or "checkpoint" in location2:
                            return "challenge", None, "Instagram akkauntda tasdiqlash (challenge/checkpoint) talab qildi."
                        if "login" in location2:
                            return "expired", None, "Instagram login sahifasiga yo'naltirdi — cookie eskirgan."
                    if resp2.status == 429:
                        return "rate_limited", None, "Instagram vaqtincha so'rovlarni chekladi (429)."
                    if resp2.status == 200:
                        body2 = await resp2.text()
                        if "challenge_required" in body2.lower() or "checkpoint_required" in body2.lower():
                            return "challenge", None, "Instagram challenge/checkpoint tasdiqlashini talab qildi."
                        if '"is_logged_in":true' in body2.replace(" ", "").lower() or (
                            cookies.get("ds_user_id")
                            and f'"viewerId":"{cookies["ds_user_id"]}"' in body2.replace(" ", "")
                        ):
                            return "active", None, None

                    return None, None, f"Avtomatik tekshiruv aniq natija bermadi (HTTP {resp2.status})."
        except (aiohttp.ClientError, asyncio.TimeoutError):
            # Do NOT falsely mark an active cookie as expired on transient network error.
            return None, None, "Instagram tekshiruvida tarmoq xatosi yoki timeout yuz berdi."

    async def mark_and_notify_invalid(
        self,
        bot: "Bot",
        *,
        cookie_version: str | None,
        status: str,
        error_message: str,
    ) -> int:
        if not cookie_version:
            return 0
        safe_status = status if status in {"expired", "challenge", "decrypt_error"} else "expired"
        safe_error = redact_cookie_secrets(error_message)[:260]
        async with self._meta_lock:
            meta = await self.get_meta()
            if meta.get("version") != cookie_version:
                return 0
            meta["status"] = safe_status
            meta["last_checked_at"] = int(time.time())
            meta["last_error"] = safe_error
            await self._save_meta(meta)
        return await self.notify_admins_expired(
            bot,
            cookie_version=cookie_version,
            status=safe_status,
            error_message=safe_error,
        )

    async def notify_admins_expired(
        self,
        bot: "Bot",
        *,
        cookie_version: str | None,
        status: str = "expired",
        error_message: str = "",
    ) -> int:
        """Send a single deduplicated alert to admins ONLY when cookie becomes invalid."""
        if not cookie_version:
            return 0
        async with self._alert_lock:
            async with self._meta_lock:
                meta = await self.get_meta()
                if meta.get("version") != cookie_version:
                    return 0
                if meta.get("alert_sent_for_version") == cookie_version:
                    return 0

            admins = await self.database.list_admins(self.settings.admin_ids)
            admin_ids = sorted({int(item["user_id"]) for item in admins})
            if not admin_ids:
                return 0

            username = meta.get("username")
            account_label = f"@{html.escape(str(username))}" if username else (
                html.escape(str(meta.get("ds_user_id_masked") or "Instagram akkaunt"))
            )
            if status == "challenge":
                title = "⚠️ <b>Instagram cookie tasdiqlash (challenge) talab qildi!</b>"
                action_hint = "Instagram ilovasida tasdiqlang yoki yangi <code>cookie.txt</code> yuklang."
            elif status == "decrypt_error":
                title = "🔴 <b>Instagram cookie ochib bo'lmadi!</b>"
                action_hint = "<code>SESSION_VAULT_KEY</code> ni tekshiring yoki yangi <code>cookie.txt</code> yuklang."
            else:
                title = "🚨 <b>Instagram cookie eskirdi — almashtiring!</b>"
                action_hint = "Yangi <code>cookie.txt</code> faylini admin paneldan yuklab bering."

            reason = html.escape(redact_cookie_secrets(error_message)[:260]) if error_message else "Sessiya yaroqsiz bo'lib qoldi."
            text = (
                f"{title}\n\n"
                f"<b>Akkaunt:</b> {account_label}\n"
                f"<b>Sabab:</b> {reason}\n\n"
                f"{action_hint}"
            )

            from aiogram.utils.keyboard import InlineKeyboardBuilder

            builder = InlineKeyboardBuilder()
            builder.button(text="♻️ Cookie almashtirish", callback_data="adm:ig_cookie_replace")
            builder.button(text="📸 Instagramni sozlash", callback_data="adm:instagram")
            builder.adjust(1)
            markup = builder.as_markup()

            sent = 0
            for admin_id in admin_ids:
                try:
                    await bot.send_message(
                        chat_id=admin_id,
                        text=text,
                        reply_markup=markup,
                    )
                    sent += 1
                except Exception as exc:
                    logger.warning(
                        "Failed to deliver Instagram cookie alert to admin %s (%s).",
                        admin_id,
                        type(exc).__name__,
                    )

            if sent > 0:
                async with self._meta_lock:
                    meta = await self.get_meta()
                    if meta.get("version") == cookie_version:
                        meta["alert_sent_for_version"] = cookie_version
                        await self._save_meta(meta)
            return sent
