"""Navbatdagi havolalarni bazada saqlaydi, restartdan keyin qayta ishga tushiradi."""
from __future__ import annotations

import logging
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.types import Message, Update

logger = logging.getLogger(__name__)

MAX_AGE_SECONDS = 3600
MAX_RESTORES = 2  # botni yiqitadigan havola cheksiz qaytarilmasin


class PendingJobs:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._run(
            "CREATE TABLE IF NOT EXISTS pending_jobs ("
            "job_id TEXT PRIMARY KEY, message TEXT NOT NULL, "
            "created REAL NOT NULL, restores INTEGER NOT NULL DEFAULT 0)"
        )

    def _run(self, sql: str, params: tuple = ()) -> list:
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            return db.execute(sql, params).fetchall()

    def add(self, job_id: str, message: str) -> None:
        self._run(
            "INSERT OR IGNORE INTO pending_jobs(job_id, message, created) VALUES(?, ?, ?)",
            (job_id, message, time.time()),
        )

    def remove(self, job_id: str) -> None:
        self._run("DELETE FROM pending_jobs WHERE job_id=?", (job_id,))

    async def restore(self, bot: Bot, dispatcher: Dispatcher) -> int:
        """Saqlangan xabarlarni handlerlarga qaytadan beradi."""
        self._run(
            "DELETE FROM pending_jobs WHERE created < ? OR restores >= ?",
            (time.time() - MAX_AGE_SECONDS, MAX_RESTORES),
        )
        rows = self._run("SELECT job_id, message FROM pending_jobs ORDER BY created")
        for number, (job_id, raw) in enumerate(rows, start=1):
            self._run("UPDATE pending_jobs SET restores = restores + 1 WHERE job_id=?", (job_id,))
            try:
                message = Message.model_validate_json(raw, context={"bot": bot})
                await dispatcher.feed_update(bot, Update(update_id=number, message=message))
            except Exception:
                logger.exception("Could not restore job %s", job_id)
        return len(rows)
