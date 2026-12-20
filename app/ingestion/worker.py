"""In-process worker: N asyncio tasks claim records with SELECT ... FOR UPDATE SKIP LOCKED.

Restart-safe (records left PROCESSING are re-queued on startup) and horizontally
scalable: the same code can run in separate worker containers later.
"""

import asyncio
import logging

from app.config import settings
from app.database import AsyncSessionLocal
from app.ingestion.pipeline import process_record
from app.repositories import records as records_repo

log = logging.getLogger(__name__)


class Worker:
    def __init__(self, concurrency: int | None = None):
        self.concurrency = concurrency or settings.worker_concurrency
        self._tasks: list[asyncio.Task] = []
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()

    def notify(self) -> None:
        """Called after intake so new records start without waiting for the next poll."""
        self._wake.set()

    async def start(self) -> None:
        async with AsyncSessionLocal() as s:
            n = await records_repo.reset_interrupted(s)
        if n:
            log.info("Re-queued %d interrupted record(s)", n)
        self._tasks = [asyncio.create_task(self._loop(i), name=f"ingestion-worker-{i}")
                       for i in range(self.concurrency)]

    async def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _loop(self, n: int) -> None:
        while not self._stop.is_set():
            try:
                async with AsyncSessionLocal() as s:
                    record_id = await records_repo.claim_next(s)
                if record_id is None:
                    self._wake.clear()
                    try:
                        await asyncio.wait_for(self._wake.wait(), timeout=settings.worker_poll_seconds)
                    except asyncio.TimeoutError:
                        pass
                    continue
                await process_record(record_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Worker %d loop error", n)
                await asyncio.sleep(2)


worker = Worker()
