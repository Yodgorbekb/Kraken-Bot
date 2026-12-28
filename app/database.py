from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import aiosqlite


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.path) as db:
            await db.execute("PRAGMA journal_mode=WAL")
            await db.execute("PRAGMA synchronous=NORMAL")
            await db.execute("PRAGMA foreign_keys=ON")
            await db.execute("PRAGMA busy_timeout=5000")
            await db.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT,
                    first_name TEXT,
                    first_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    last_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    blocked INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS admins (
                    user_id INTEGER PRIMARY KEY,
                    role TEXT NOT NULL DEFAULT 'admin',
                    added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS channels (
                    chat_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    invite_url TEXT,
                    added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS downloads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    platform TEXT NOT NULL DEFAULT 'youtube',
                    media_kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    finished_at TEXT,
                    error TEXT
                );

                CREATE TABLE IF NOT EXISTS broadcasts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    admin_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL,
                    chat_id INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'draft',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE INDEX IF NOT EXISTS idx_downloads_user
                    ON downloads(user_id);
                CREATE INDEX IF NOT EXISTS idx_downloads_status
                    ON downloads(status);
                """
            )

            # Remove obsolete OAuth tables from the earlier Meta App implementation.
            await db.execute("DROP TABLE IF EXISTS instagram_oauth_states")
            await db.execute("DROP TABLE IF EXISTS instagram_connections")

            # Migrate databases created by earlier versions.
            columns = await (await db.execute("PRAGMA table_info(channels)")).fetchall()
            column_names = {row[1] for row in columns}
            if "invite_url" not in column_names:
                await db.execute("ALTER TABLE channels ADD COLUMN invite_url TEXT")

            await db.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES('mandatory_subscription', '0')"
            )
            await db.commit()

    async def _execute(
        self,
        sql: str,
        parameters: tuple[Any, ...] = (),
        *,
        fetch: str | None = None,
        return_id: bool = False,
    ):
        async with self._lock:
            async with aiosqlite.connect(self.path) as db:
                db.row_factory = aiosqlite.Row
                await db.execute("PRAGMA busy_timeout=5000")
                cursor = await db.execute(sql, parameters)
                await db.commit()
                if fetch == "one":
                    return await cursor.fetchone()
                if fetch == "all":
                    return await cursor.fetchall()
                return cursor.lastrowid if return_id else cursor.rowcount

    async def record_user(
        self,
        user_id: int,
        username: str | None,
        first_name: str | None,
    ) -> None:
        await self._execute(
            """
            INSERT INTO users(user_id, username, first_name)
            VALUES(?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
              username=excluded.username,
              first_name=excluded.first_name,
              last_seen=CURRENT_TIMESTAMP,
              blocked=0
            """,
            (user_id, username, first_name),
        )

    async def mark_blocked(self, user_id: int) -> None:
        await self._execute(
            "UPDATE users SET blocked=1 WHERE user_id=?",
            (user_id,),
        )

    async def is_admin(
        self,
        user_id: int,
        configured_admins: frozenset[int],
    ) -> bool:
        if user_id in configured_admins:
            return True
        row = await self._execute(
            "SELECT 1 FROM admins WHERE user_id=?",
            (user_id,),
            fetch="one",
        )
        return row is not None

    async def add_admin(self, user_id: int) -> None:
        await self._execute(
            "INSERT OR IGNORE INTO admins(user_id, role) VALUES(?, 'admin')",
            (user_id,),
        )

    async def remove_admin(
        self,
        user_id: int,
        owner_ids: frozenset[int],
    ) -> bool:
        if user_id in owner_ids:
            return False
        await self._execute("DELETE FROM admins WHERE user_id=?", (user_id,))
        return True

    async def list_admins(self, owner_ids: frozenset[int]):
        rows = await self._execute(
            "SELECT user_id, role, added_at FROM admins ORDER BY added_at",
            fetch="all",
        )
        return [
            {
                "user_id": item["user_id"],
                "role": item["role"],
                "added_at": item["added_at"],
            }
            for item in rows
        ] + [
            {
                "user_id": user_id,
                "role": "owner",
                "added_at": "config",
            }
            for user_id in sorted(owner_ids)
        ]

    async def set_setting(self, key: str, value: str) -> None:
        await self._execute(
            """
            INSERT INTO settings(key, value) VALUES(?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
            """,
            (key, value),
        )

    async def get_setting(self, key: str, default: str = "") -> str:
        row = await self._execute(
            "SELECT value FROM settings WHERE key=?",
            (key,),
            fetch="one",
        )
        return str(row["value"]) if row else default

    async def delete_setting(self, key: str) -> None:
        await self._execute("DELETE FROM settings WHERE key=?", (key,))

    async def add_channel(
        self,
        chat_id: str,
        title: str,
        invite_url: str | None = None,
    ) -> None:
        await self._execute(
            """
            INSERT INTO channels(chat_id, title, invite_url)
            VALUES(?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET
              title=excluded.title,
              invite_url=excluded.invite_url
            """,
            (chat_id, title, invite_url),
        )

    async def remove_channel(self, chat_id: str) -> None:
        await self._execute("DELETE FROM channels WHERE chat_id=?", (chat_id,))

    async def list_channels(self):
        rows = await self._execute(
            "SELECT chat_id, title, invite_url, added_at FROM channels ORDER BY added_at",
            fetch="all",
        )
        return [dict(row) for row in rows]

    async def start_download(
        self,
        user_id: int,
        platform: str,
        kind: str,
    ) -> int:
        return await self._execute(
            """
            INSERT INTO downloads(user_id, platform, media_kind, status)
            VALUES(?, ?, ?, 'queued')
            """,
            (user_id, platform, kind),
            return_id=True,
        )

    async def recover_stale_downloads(self) -> int:
        """Mark jobs from a previous process as failed after a restart."""
        return int(
            await self._execute(
                """
                UPDATE downloads
                SET status='failed',
                    error='Bot qayta ishga tushgani sababli oldingi vazifa tiklanmadi.',
                    finished_at=CURRENT_TIMESTAMP
                WHERE status IN ('queued', 'running')
                """
            ) or 0
        )

    async def get_recent_download_errors(self, limit: int = 5) -> list[dict[str, Any]]:
        rows = await self._execute(
            """
            SELECT id, user_id, platform, media_kind, error, created_at, finished_at
            FROM downloads
            WHERE status='failed' AND error IS NOT NULL
            ORDER BY id DESC
            LIMIT ?
            """,
            (max(1, min(20, limit)),),
            fetch="all",
        )
        return [dict(row) for row in rows]

    async def get_platform_statistics(self) -> dict[str, dict[str, int]]:
        rows = await self._execute(
            """
            SELECT platform,
                   COUNT(*) AS total,
                   SUM(CASE WHEN status='success' THEN 1 ELSE 0 END) AS success,
                   SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed,
                   SUM(CASE WHEN status IN ('queued','running') THEN 1 ELSE 0 END) AS active
            FROM downloads
            GROUP BY platform
            ORDER BY platform
            """,
            fetch="all",
        )
        return {
            str(row["platform"]): {
                "total": int(row["total"] or 0),
                "success": int(row["success"] or 0),
                "failed": int(row["failed"] or 0),
                "active": int(row["active"] or 0),
            }
            for row in rows
        }

    async def finish_download(
        self,
        download_id: int,
        status: str,
        error: str | None = None,
    ) -> None:
        await self._execute(
            """
            UPDATE downloads
            SET status=?, error=?, finished_at=CURRENT_TIMESTAMP
            WHERE id=?
            """,
            (status, error[:500] if error else None, download_id),
        )

    async def get_statistics(self) -> dict[str, int]:
        queries = {
            "users": "SELECT COUNT(*) AS n FROM users",
            "blocked": "SELECT COUNT(*) AS n FROM users WHERE blocked=1",
            "downloads": "SELECT COUNT(*) AS n FROM downloads",
            "success": "SELECT COUNT(*) AS n FROM downloads WHERE status='success'",
            "failed": "SELECT COUNT(*) AS n FROM downloads WHERE status='failed'",
            "active": "SELECT COUNT(*) AS n FROM downloads WHERE status IN ('queued','running')",
            "today": "SELECT COUNT(*) AS n FROM downloads WHERE date(created_at, '+5 hours')=date('now', '+5 hours')",
        }
        result: dict[str, int] = {}
        for key, sql in queries.items():
            row = await self._execute(sql, fetch="one")
            result[key] = int(row["n"]) if row else 0
        return result

    async def get_user_ids(self) -> list[int]:
        rows = await self._execute(
            "SELECT user_id FROM users WHERE blocked=0",
            fetch="all",
        )
        return [int(row["user_id"]) for row in rows]

    async def get_user_summary(self) -> dict[str, int]:
        row = await self._execute(
            """
            SELECT
              COUNT(*) AS total,
              SUM(CASE WHEN date(last_seen, '+5 hours')=date('now', '+5 hours') THEN 1 ELSE 0 END) AS active_today,
              SUM(CASE WHEN blocked=1 THEN 1 ELSE 0 END) AS blocked
            FROM users
            """,
            fetch="one",
        )
        return {
            "total": int(row["total"] or 0),
            "active_today": int(row["active_today"] or 0),
            "blocked": int(row["blocked"] or 0),
        }
