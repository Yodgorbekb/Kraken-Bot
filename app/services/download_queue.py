from __future__ import annotations

import asyncio
import logging
import shutil
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

logger = logging.getLogger(__name__)

JobRunner = Callable[[], Awaitable[None]]
ErrorHandler = Callable[[str], Awaitable[None]]


class QueueStoppedError(RuntimeError):
    pass


class InsufficientStorageError(RuntimeError):
    pass


@dataclass(slots=True)
class DownloadJob:
    job_id: str
    user_id: int
    runner: JobRunner
    on_error: ErrorHandler
    reserved_bytes: int = 0
    source: str | None = None  # restartdan keyin tiklash uchun xabar JSON'i


class FairUserQueue:
    """FIFO per user, round-robin between users.

    A user may have many queued jobs, but only one job from that user is
    selected each time their lane returns to the ready list.
    """

    def __init__(self) -> None:
        self._ready_users: asyncio.Queue[int] = asyncio.Queue()
        self._lanes: dict[int, deque[DownloadJob]] = {}
        self._queued = 0
        self._unfinished = 0
        self._finished = asyncio.Event()
        self._finished.set()

    def put_nowait(self, job: DownloadJob) -> None:
        lane = self._lanes.get(job.user_id)
        if lane is None:
            lane = deque()
            self._lanes[job.user_id] = lane
            self._ready_users.put_nowait(job.user_id)
        lane.append(job)
        self._queued += 1
        self._unfinished += 1
        self._finished.clear()

    async def get(self) -> DownloadJob:
        user_id = await self._ready_users.get()
        lane = self._lanes.get(user_id)
        if not lane:
            self._ready_users.task_done()
            raise RuntimeError("Fair queue contained an empty user lane.")
        job = lane.popleft()
        self._queued -= 1
        if lane:
            self._ready_users.put_nowait(user_id)
        else:
            self._lanes.pop(user_id, None)
        self._ready_users.task_done()
        return job

    def qsize(self) -> int:
        return self._queued

    def empty(self) -> bool:
        return self._queued == 0

    def task_done(self) -> None:
        self._unfinished -= 1
        if self._unfinished < 0:
            self._unfinished = 0
            raise ValueError("task_done() called too many times")
        if self._unfinished == 0:
            self._finished.set()

    async def join(self) -> None:
        await self._finished.wait()


class DownloadQueue:
    """Unbounded, fair per-user queue with a fixed number of workers."""

    def __init__(
        self,
        *,
        workers: int,
        download_dir: Path,
        min_free_disk_mb: int = 512,
        storage_wait_seconds: int = 60,
        pending=None,
    ) -> None:
        self.pending = pending
        self.download_dir = download_dir
        self.worker_count = max(1, workers)
        self.min_free_bytes = max(0, min_free_disk_mb) * 1024 * 1024
        self.storage_wait_seconds = max(5, min(180, storage_wait_seconds))
        self.queue = FairUserQueue()
        self._tasks: list[asyncio.Task[None]] = []
        self._accepting = False
        self._job_ids: set[str] = set()
        self._active_jobs = 0
        self._reserved_bytes = 0
        self._storage_condition = asyncio.Condition()

    @property
    def queued_count(self) -> int:
        return self.queue.qsize()

    @property
    def active_count(self) -> int:
        return self._active_jobs

    @property
    def accepted_count(self) -> int:
        return self.queue.qsize() + self._active_jobs

    @property
    def reserved_bytes(self) -> int:
        return self._reserved_bytes

    async def start(self) -> None:
        if self._tasks:
            return
        self._accepting = True
        self._tasks = [
            asyncio.create_task(self._worker(i), name=f"download-worker-{i}")
            for i in range(1, self.worker_count + 1)
        ]
        logger.info(
            "Download queue started: workers=%d policy=per-user-round-robin",
            self.worker_count,
        )

    def enqueue(self, job: DownloadJob) -> int:
        if not self._accepting:
            raise QueueStoppedError("Yuklash xizmati qayta ishga tushirilmoqda.")
        if job.job_id in self._job_ids:
            return self.queue.qsize()
        self._job_ids.add(job.job_id)
        if self.pending is not None and job.source:
            try:
                self.pending.add(job.job_id, job.source)
            except Exception:
                logger.exception("Could not persist job %s", job.job_id)
        self.queue.put_nowait(job)
        return self.queue.qsize()

    async def _reserve_storage(self, required_bytes: int) -> None:
        if required_bytes <= 0:
            return

        deadline = asyncio.get_running_loop().time() + self.storage_wait_seconds
        async with self._storage_condition:
            while True:
                try:
                    free_bytes = shutil.disk_usage(self.download_dir).free
                except OSError as exc:
                    raise InsufficientStorageError(
                        "Disk bo'sh joyini tekshirib bo'lmadi."
                    ) from exc
                available = free_bytes - self._reserved_bytes
                if available >= required_bytes + self.min_free_bytes:
                    self._reserved_bytes += required_bytes
                    return

                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise InsufficientStorageError(
                        "Diskda yetarli bo'sh joy yo'q. Vaqtinchalik fayllarni tozalang "
                        "yoki MAX_DOWNLOAD_MB/MIN_FREE_DISK_MB qiymatlarini tekshiring."
                    )
                try:
                    await asyncio.wait_for(
                        self._storage_condition.wait(),
                        timeout=min(10, remaining),
                    )
                except asyncio.TimeoutError:
                    continue

    async def _release_storage(self, amount: int) -> None:
        if amount <= 0:
            return
        async with self._storage_condition:
            self._reserved_bytes = max(0, self._reserved_bytes - amount)
            self._storage_condition.notify_all()

    async def _worker(self, index: int) -> None:
        while True:
            job = await self.queue.get()
            self._active_jobs += 1
            reserved = False
            cancelled = False
            try:
                await self._reserve_storage(job.reserved_bytes)
                reserved = job.reserved_bytes > 0
                logger.info(
                    "Worker %d started job=%s user=%s active=%d queued=%d reserved_mb=%.1f",
                    index,
                    job.job_id,
                    job.user_id,
                    self._active_jobs,
                    self.queue.qsize(),
                    self._reserved_bytes / (1024 * 1024),
                )
                await job.runner()
            except asyncio.CancelledError:
                cancelled = True
                raise
            except InsufficientStorageError as exc:
                logger.warning("Storage reservation refused for %s: %s", job.job_id, exc)
                try:
                    await job.on_error(str(exc))
                except Exception:
                    logger.exception("Could not report storage reservation error")
            except Exception:
                logger.exception("Download worker failed: %s", job.job_id)
                try:
                    await job.on_error(
                        "Yuklashda xatolik yuz berdi. Qayta urinib ko'ring."
                    )
                except Exception:
                    logger.exception("Could not report queue job error")
            finally:
                if reserved:
                    await self._release_storage(job.reserved_bytes)
                self._active_jobs = max(0, self._active_jobs - 1)
                self._job_ids.discard(job.job_id)
                if self.pending is not None and job.source and not cancelled:
                    try:
                        self.pending.remove(job.job_id)
                    except Exception:
                        logger.exception("Could not remove persisted job %s", job.job_id)
                self.queue.task_done()

    async def close(self, drain_timeout: float = 120.0) -> None:
        self._accepting = False
        if self._tasks:
            try:
                await asyncio.wait_for(self.queue.join(), timeout=drain_timeout)
            except asyncio.TimeoutError:
                logger.warning("Queue drain timed out; in-memory queued work will be lost.")
            for task in self._tasks:
                task.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks.clear()
        logger.info("Download queue stopped")
