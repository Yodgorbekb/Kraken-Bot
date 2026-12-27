from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from app.config import Settings
from app.database import Database
from app.services.account_vault import AccountVault, AccountVaultError

logger = logging.getLogger(__name__)

SESSION_SETTING = "telegram_userbot.session.v2"
USERNAME_SETTING = "telegram_userbot.username"


class UserbotNotReady(RuntimeError):
    pass


class RecipientNotKnown(RuntimeError):
    pass


class UserbotLoginError(RuntimeError):
    pass


class UserbotDelivery:
    def __init__(self, settings: Settings, database: Database) -> None:
        self.settings = settings
        self.database = database
        self.vault = AccountVault(settings.bot_token, settings.session_vault_key)
        self.client = None
        self.username: str | None = None
        self.user_id: int | None = None
        self.phone: str | None = None
        self.phone_code_hash: str | None = None
        self.ready = False
        self._send_semaphore = asyncio.Semaphore(getattr(settings, 'userbot_concurrency', 2))
        self._client_lock = asyncio.Lock()
        self._login_lock = asyncio.Lock()

    @property
    def credentials_ready(self) -> bool:
        return bool(self.settings.userbot_api_id and self.settings.userbot_api_hash)

    def _legacy_session_files(self) -> tuple[Path, ...]:
        base = Path(self.settings.userbot_session).expanduser()
        session_file = base if base.suffix == ".session" else base.with_suffix(".session")
        return (
            session_file,
            Path(str(session_file) + "-wal"),
            Path(str(session_file) + "-shm"),
        )

    def _remove_legacy_session_files(self) -> None:
        for path in self._legacy_session_files():
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.warning("Could not remove migrated legacy session file: %s", path.name)

    async def _save_session(self) -> None:
        if self.client is None or not self.client.is_connected():
            raise UserbotLoginError("Telegram sessiyasi ochiq emas.")
        if not await self.client.is_user_authorized():
            raise UserbotLoginError("Telegram akkaunti hali tasdiqlanmagan.")
        me = await self.client.get_me()
        from telethon.sessions import StringSession
        session_string = StringSession.save(self.client.session)
        if not session_string:
            raise UserbotLoginError("Telegram session string yaratilmadi.")

        encrypted = self.vault.encrypt(session_string)
        await self.database.set_setting(SESSION_SETTING, encrypted)
        await self.database.set_setting(USERNAME_SETTING, me.username or "")
        self.username = me.username
        self.user_id = me.id
        self.ready = True
        logger.info(
            "Telegram Userbot authorized and encrypted session stored: user_id=%s username=%s",
            self.user_id,
            self.username or "(no username)",
        )

    async def _new_string_client(self):
        from telethon import TelegramClient
        from telethon.sessions import StringSession

        if not self.credentials_ready:
            raise UserbotLoginError(
                "Telegram API ID va API HASH .env faylida bo'lishi kerak."
            )
        client = TelegramClient(
            StringSession(),
            self.settings.userbot_api_id,
            self.settings.userbot_api_hash,
            request_retries=5,
            connection_retries=5,
            auto_reconnect=True,
        )
        await client.connect()
        return client

    async def start(self) -> None:
        if not getattr(self.settings, "userbot_enabled", True):
            logger.info("Userbot disabled by USERBOT_ENABLED setting.")
            return
        if not self.credentials_ready:
            logger.info("Userbot disabled: USERBOT_API_ID or USERBOT_API_HASH is missing.")
            return

        async with self._client_lock:
            if self.client is not None and self.ready:
                return

            try:
                from telethon import TelegramClient
                from telethon.sessions import StringSession

                encrypted = await self.database.get_setting(SESSION_SETTING, "")
                migrated_legacy = False
                if encrypted:
                    try:
                        session = StringSession(self.vault.decrypt(encrypted))
                    except AccountVaultError:
                        logger.exception("Could not decrypt saved Telegram Userbot session.")
                        return
                else:
                    # One-time migration: move the existing Telethon SQLite
                    # session into the encrypted, database-backed session.
                    session_path = Path(self.settings.userbot_session).expanduser()
                    session_file = (
                        session_path
                        if session_path.suffix == ".session"
                        else session_path.with_suffix(".session")
                    )
                    if session_file.exists():
                        try:
                            session_file.parent.mkdir(parents=True, exist_ok=True)
                            session_file.parent.chmod(0o700)
                            session_file.chmod(0o600)
                        except OSError:
                            pass
                        session = str(session_path)
                        migrated_legacy = True
                    else:
                        session = StringSession()

                self.client = TelegramClient(
                    session,
                    self.settings.userbot_api_id,
                    self.settings.userbot_api_hash,
                    request_retries=5,
                    connection_retries=5,
                    auto_reconnect=True,
                )
                await self.client.connect()

                if not await self.client.is_user_authorized():
                    logger.info(
                        "Telegram Userbot is not logged in yet; use /admin -> Telegram Userbot -> Login."
                    )
                    self.ready = False
                    return

                await self._save_session()
                if migrated_legacy:
                    self._remove_legacy_session_files()
            except Exception:
                logger.exception("Userbot connection failed.")
                if self.client is not None:
                    try:
                        await self.client.disconnect()
                    except Exception:
                        pass
                self.client = None
                self.ready = False

    async def begin_login(self, phone: str) -> None:
        async with self._login_lock:
            if not self.credentials_ready:
                raise UserbotLoginError(
                    "Telegram API ID va API HASH .env faylida topilmadi."
                )
            phone = phone.strip().replace(" ", "").replace("-", "")
            if not phone.startswith("+") or not phone[1:].isdigit() or len(phone) < 8:
                raise UserbotLoginError("Telefon raqamini xalqaro formatda yuboring. Masalan: +998901234567")

            if self.client is not None:
                try:
                    await self.client.disconnect()
                except Exception:
                    pass
                self.client = None
                self.ready = False

            try:
                self.client = await self._new_string_client()
                sent = await self.client.send_code_request(phone)
                self.phone = phone
                self.phone_code_hash = sent.phone_code_hash
            except Exception as exc:
                self.phone = None
                self.phone_code_hash = None
                if self.client is not None:
                    try:
                        await self.client.disconnect()
                    except Exception:
                        pass
                self.client = None
                logger.warning("Telegram Userbot code request failed: %s", type(exc).__name__)
                raise UserbotLoginError(
                    "Telegram tasdiqlash kodini yubora olmadi. Raqamni tekshiring va keyinroq urinib ko'ring."
                ) from exc

    async def complete_login_code(self, code: str) -> bool:
        async with self._login_lock:
            if self.client is None or not self.phone or not self.phone_code_hash:
                raise UserbotLoginError("Login so'rovi eskirgan. Qayta boshlang.")
            clean_code = "".join(ch for ch in code if ch.isdigit())
            if not clean_code or len(clean_code) > 10:
                raise UserbotLoginError("Telegram tasdiqlash kodi noto'g'ri.")

            try:
                from telethon.errors import SessionPasswordNeededError
                await self.client.sign_in(
                    phone=self.phone,
                    code=clean_code,
                    phone_code_hash=self.phone_code_hash,
                )
            except SessionPasswordNeededError:
                return False
            except Exception as exc:
                logger.warning("Telegram Userbot code confirmation failed: %s", type(exc).__name__)
                raise UserbotLoginError(
                    "Telegram kodi qabul qilinmadi yoki muddati o'tdi. Qayta urinib ko'ring."
                ) from exc

            await self._save_session()
            self.phone = None
            self.phone_code_hash = None
            return True

    async def complete_login_password(self, password: str) -> None:
        async with self._login_lock:
            if self.client is None:
                raise UserbotLoginError("Telegram login jarayoni topilmadi. Qayta boshlang.")
            try:
                await self.client.sign_in(password=password)
                await self._save_session()
            except Exception as exc:
                logger.warning("Telegram Userbot 2FA confirmation failed: %s", type(exc).__name__)
                raise UserbotLoginError(
                    "2FA paroli noto'g'ri yoki Telegram tasdiqlamadi."
                ) from exc
            finally:
                self.phone = None
                self.phone_code_hash = None

    async def cancel_login(self) -> None:
        async with self._login_lock:
            if self.client is not None and not self.ready:
                try:
                    await self.client.disconnect()
                except Exception:
                    pass
                self.client = None
            self.phone = None
            self.phone_code_hash = None

    async def logout(self) -> None:
        async with self._login_lock:
            if self.client is not None:
                try:
                    if self.ready:
                        await self.client.log_out()
                    else:
                        await self.client.disconnect()
                except Exception:
                    logger.exception("Telegram Userbot logout operation failed.")
                finally:
                    self.client = None
            await self.database.set_setting(SESSION_SETTING, "")
            await self.database.set_setting(USERNAME_SETTING, "")
            self._remove_legacy_session_files()
            self.ready = False
            self.username = None
            self.user_id = None
            self.phone = None
            self.phone_code_hash = None

    async def send_file(
        self,
        recipient_id: int,
        file_path: Path,
        caption: str,
    ) -> None:
        if not self.ready or self.client is None:
            raise UserbotNotReady("Userbot akkaunti tayyor emas.")

        size_mb = file_path.stat().st_size / (1024 * 1024)
        if size_mb > self.settings.userbot_max_file_mb:
            raise UserbotNotReady("Fayl Userbot uchun belgilangan hajmdan katta.")

        try:
            peer = await self.client.get_input_entity(recipient_id)
        except Exception as exc:
            raise RecipientNotKnown("USERBOT_RECIPIENT_NOT_FOUND") from exc

        attributes = None
        thumbnail = None
        is_video = file_path.suffix.lower() in {".mp4", ".m4v", ".mov", ".webm", ".mkv"}
        if is_video:
            try:
                import json
                import subprocess
                probe = await asyncio.to_thread(
                    subprocess.run,
                    [
                        "ffprobe", "-v", "error",
                        "-select_streams", "v:0",
                        "-show_entries", "stream=width,height:format=duration",
                        "-of", "json", str(file_path),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=12,
                    check=False,
                )
                if probe.returncode == 0:
                    metadata = json.loads(probe.stdout or "{}")
                    stream = (metadata.get("streams") or [{}])[0]
                    duration = int(float((metadata.get("format") or {}).get("duration") or 0))
                    width = int(stream.get("width") or 0)
                    height = int(stream.get("height") or 0)
                    if width > 0 and height > 0:
                        from telethon.tl.types import DocumentAttributeVideo
                        attributes = [
                            DocumentAttributeVideo(
                                duration=max(1, duration),
                                w=width,
                                h=height,
                                supports_streaming=True,
                            )
                        ]
                    thumb_path = file_path.parent / f".{file_path.stem}-thumb.jpg"
                    thumbnail_result = await asyncio.to_thread(
                        subprocess.run,
                        [
                            "ffmpeg", "-hide_banner", "-loglevel", "error",
                            "-ss", "1", "-i", str(file_path),
                            "-frames:v", "1", "-vf", "scale=320:-2",
                            "-q:v", "4", "-y", str(thumb_path),
                        ],
                        capture_output=True,
                        timeout=20,
                        check=False,
                    )
                    if thumbnail_result.returncode == 0 and thumb_path.exists():
                        thumbnail = str(thumb_path)
            except Exception as exc:
                logger.debug("Could not prepare Userbot video attributes: %s", type(exc).__name__)

        from telethon.errors import FloodWaitError
        async with self._send_semaphore:
            try:
                for attempt in range(3):
                    try:
                        await self.client.send_file(
                            peer,
                            str(file_path),
                            caption=caption[:900],
                            supports_streaming=is_video,
                            attributes=attributes,
                            thumb=thumbnail,
                            part_size_kb=512,
                        )
                        break
                    except FloodWaitError as exc:
                        if attempt >= 2 or int(exc.seconds) > 120:
                            raise
                        wait_seconds = max(1, int(exc.seconds)) + 1
                        logger.warning("Telegram Userbot FloodWait: sleeping %s seconds.", wait_seconds)
                        await asyncio.sleep(wait_seconds)
            finally:
                if thumbnail:
                    try:
                        Path(thumbnail).unlink(missing_ok=True)
                    except OSError:
                        pass

    async def close(self) -> None:
        async with self._client_lock:
            if self.client is not None:
                try:
                    if self.ready:
                        try:
                            await self._save_session()
                        except Exception as exc:
                            logger.warning("Could not save Userbot session on close: %s", type(exc).__name__)
                    await self.client.disconnect()
                finally:
                    self.client = None
            self.ready = False
