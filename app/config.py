from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True, slots=True)
class Settings:
    bot_token: str
    admin_ids: frozenset[int]
    download_dir: Path
    database_path: Path
    max_download_mb: int
    max_duration_minutes: int
    bot_upload_limit_mb: int
    userbot_enabled: bool
    userbot_api_id: int | None
    userbot_api_hash: str | None
    userbot_session: str
    userbot_max_file_mb: int
    download_workers: int
    metadata_workers: int
    min_free_disk_mb: int
    session_vault_key: str = ""
    bot_username: str = "@TortibOlBot"
    cobalt_api_url: str = ""
    cobalt_api_key: str = ""
    userbot_concurrency: int = 2
    download_wait_seconds: int = 60

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv(override=False)

        admin_ids: set[int] = set()
        for raw_id in os.getenv("ADMIN_IDS", "").split(","):
            raw_id = raw_id.strip()
            if raw_id:
                try:
                    admin_ids.add(int(raw_id))
                except ValueError as exc:
                    raise ValueError(
                        "ADMIN_IDS ichida faqat raqamli Telegram ID'lari bo'lishi kerak."
                    ) from exc

        api_id_raw = os.getenv("USERBOT_API_ID", "").strip()
        try:
            api_id = int(api_id_raw) if api_id_raw else None
        except ValueError as exc:
            raise ValueError("USERBOT_API_ID butun son bo'lishi kerak.") from exc

        api_hash = os.getenv("USERBOT_API_HASH", "").strip() or None
        raw_userbot_enabled = os.getenv("USERBOT_ENABLED", "").strip().lower()
        if raw_userbot_enabled in {"0", "false", "no", "off"}:
            userbot_enabled = False
        elif raw_userbot_enabled in {"1", "true", "yes", "on"}:
            userbot_enabled = bool(api_id and api_hash)
        else:
            # Automatically enable when both credentials are present unless explicitly disabled.
            userbot_enabled = bool(api_id and api_hash)

        return cls(
            bot_token=os.getenv("BOT_TOKEN", "").strip(),
            admin_ids=frozenset(admin_ids),
            download_dir=Path(
                os.getenv("DOWNLOAD_DIR", "downloads")
            ).expanduser(),
            database_path=Path(
                os.getenv("DATABASE_PATH", "data/tortibol.sqlite3")
            ).expanduser(),
            max_download_mb=max(
                10,
                int(os.getenv("MAX_DOWNLOAD_MB", "1800")),
            ),
            max_duration_minutes=max(
                1,
                int(os.getenv("MAX_DURATION_MINUTES", "240")),
            ),
            bot_upload_limit_mb=max(
                1,
                min(49, int(os.getenv("BOT_UPLOAD_LIMIT_MB", "49"))),
            ),
            userbot_enabled=userbot_enabled,
            userbot_api_id=api_id,
            userbot_api_hash=api_hash,
            userbot_session=os.getenv(
                "USERBOT_SESSION",
                "sessions/tortibol_userbot",
            ).strip(),
            userbot_max_file_mb=max(
                10,
                min(1900, int(os.getenv("USERBOT_MAX_FILE_MB", "1900"))),
            ),
            download_workers=max(
                1,
                min(64, int(os.getenv("DOWNLOAD_WORKERS", "3"))),
            ),
            metadata_workers=max(
                1,
                min(64, int(os.getenv("METADATA_WORKERS", "6"))),
            ),
            min_free_disk_mb=max(
                0,
                int(os.getenv("MIN_FREE_DISK_MB", "512")),
            ),
            session_vault_key=os.getenv("SESSION_VAULT_KEY", "").strip(),
            bot_username=os.getenv("BOT_USERNAME", "@TortibOlBot").strip(),
            cobalt_api_url=os.getenv("COBALT_API_URL", "").strip().rstrip("/"),
            cobalt_api_key=os.getenv("COBALT_API_KEY", "").strip(),
            userbot_concurrency=max(1, min(4, int(os.getenv("USERBOT_CONCURRENCY", "2")))),
            download_wait_seconds=max(5, min(180, int(os.getenv("DOWNLOAD_WAIT_SECONDS", "60")))),
        )
