import asyncio
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path

from app.services.download_queue import DownloadJob, DownloadQueue


class DownloadQueueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.download_dir = Path(self.temp_dir.name)

    async def asyncTearDown(self):
        self.temp_dir.cleanup()

    @staticmethod
    async def no_error(_message: str) -> None:
        raise AssertionError("Unexpected worker error")

    async def test_workers_execute_jobs_in_parallel(self):
        manager = DownloadQueue(
            workers=3,
            download_dir=self.download_dir,
            min_free_disk_mb=0,
        )
        active = 0
        max_active = 0
        lock = asyncio.Lock()

        async def runner():
            nonlocal active, max_active
            async with lock:
                active += 1
                max_active = max(max_active, active)
            await asyncio.sleep(0.05)
            async with lock:
                active -= 1

        await manager.start()
        try:
            for index in range(6):
                manager.enqueue(
                    DownloadJob(
                        job_id=f"job-{index}",
                        user_id=index,
                        runner=runner,
                        on_error=self.no_error,
                        reserved_bytes=0,
                    )
                )
            await asyncio.wait_for(manager.queue.join(), timeout=3)
            self.assertEqual(max_active, 3)
        finally:
            await manager.close()

    async def test_unbounded_queue_accepts_more_jobs_than_worker_count(self):
        manager = DownloadQueue(
            workers=1,
            download_dir=self.download_dir,
            min_free_disk_mb=0,
        )
        started = asyncio.Event()
        release = asyncio.Event()

        async def runner():
            started.set()
            await release.wait()

        await manager.start()
        try:
            for index in range(150):
                manager.enqueue(
                    DownloadJob(
                        job_id=f"job-{index}",
                        user_id=index,
                        runner=runner,
                        on_error=self.no_error,
                        reserved_bytes=0,
                    )
                )
            await asyncio.wait_for(started.wait(), timeout=1)
            self.assertEqual(manager.accepted_count, 150)
            self.assertEqual(manager.queued_count, 149)
        finally:
            release.set()
            await manager.close()

    async def test_jobs_are_round_robin_between_users(self):
        manager = DownloadQueue(
            workers=1,
            download_dir=self.download_dir,
            min_free_disk_mb=0,
        )
        order = []

        def make_runner(name):
            async def runner():
                order.append(name)
            return runner

        await manager.start()
        try:
            for user_id, job_name in (
                (10, "A1"),
                (10, "A2"),
                (20, "B1"),
                (30, "C1"),
            ):
                manager.enqueue(
                    DownloadJob(
                        job_id=job_name,
                        user_id=user_id,
                        runner=make_runner(job_name),
                        on_error=self.no_error,
                        reserved_bytes=0,
                    )
                )
            await asyncio.wait_for(manager.queue.join(), timeout=3)
            self.assertEqual(order, ["A1", "B1", "C1", "A2"])
        finally:
            await manager.close()

    async def test_disk_reservation_fails_after_bounded_wait(self):
        manager = DownloadQueue(
            workers=1,
            download_dir=self.download_dir,
            min_free_disk_mb=100,
            storage_wait_seconds=5,
        )
        errors = []
        ran = False

        async def runner():
            nonlocal ran
            ran = True

        async def on_error(message):
            errors.append(message)

        await manager.start()
        try:
            with patch(
                "app.services.download_queue.shutil.disk_usage",
                return_value=SimpleNamespace(free=0),
            ):
                manager.enqueue(
                    DownloadJob(
                        job_id="disk-wait",
                        user_id=42,
                        runner=runner,
                        on_error=on_error,
                        reserved_bytes=1024 * 1024,
                    )
                )
                await asyncio.wait_for(manager.queue.join(), timeout=7)

            self.assertFalse(ran)
            self.assertEqual(len(errors), 1)
            self.assertIn("Diskda yetarli bo'sh joy yo'q", errors[0])
            self.assertEqual(manager.reserved_bytes, 0)
        finally:
            await manager.close()

    async def test_duplicate_job_is_not_added_twice(self):
        manager = DownloadQueue(
            workers=1,
            download_dir=self.download_dir,
            min_free_disk_mb=0,
        )
        gate = asyncio.Event()

        async def runner():
            await gate.wait()

        await manager.start()
        try:
            job = DownloadJob(
                job_id="same-job",
                user_id=1,
                runner=runner,
                on_error=self.no_error,
                reserved_bytes=0,
            )
            manager.enqueue(job)
            manager.enqueue(job)
            self.assertEqual(manager.accepted_count, 1)
        finally:
            gate.set()
            await manager.close()


if __name__ == "__main__":
    unittest.main()
