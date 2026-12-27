import asyncio
import tempfile
import unittest
from pathlib import Path

from aiogram import Bot, Dispatcher, Router
from aiogram.types import Message

from app.services.download_queue import DownloadJob, DownloadQueue
from app.services.pending_jobs import PendingJobs

RAW = Message.model_validate(
    {"message_id": 3, "date": 1, "chat": {"id": 5, "type": "private"},
     "from": {"id": 5, "is_bot": False, "first_name": "a"}, "text": "https://fb.watch/x/"}
).model_dump_json(exclude_none=True, exclude_defaults=True)


class PendingJobsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = PendingJobs(self.root / "a.db")

    def count(self):
        return len(self.store._run("SELECT 1 FROM pending_jobs"))

    async def _run_job(self, runner, drain):
        queue = DownloadQueue(workers=1, download_dir=self.root, min_free_disk_mb=0, pending=self.store)
        await queue.start()

        async def on_error(message):
            pass

        queue.enqueue(DownloadJob("j", 5, runner, on_error, source=RAW))
        await asyncio.sleep(0.05)
        await queue.close(drain_timeout=drain)

    async def test_finished_job_is_removed(self):
        async def quick():
            pass

        await self._run_job(quick, 1)
        self.assertEqual(self.count(), 0)

    async def test_interrupted_job_is_restored_at_most_twice(self):
        async def slow():
            await asyncio.sleep(60)

        await self._run_job(slow, 0.05)
        self.assertEqual(self.count(), 1)
        seen, router, dispatcher = [], Router(), Dispatcher()

        @router.message()
        async def handle(message: Message):
            seen.append(message.text)

        dispatcher.include_router(router)
        bot = Bot("1:t")
        for expected in (1, 1, 0):
            self.assertEqual(await self.store.restore(bot, dispatcher), expected)
        await bot.session.close()
        self.assertEqual(seen, ["https://fb.watch/x/"] * 2)
