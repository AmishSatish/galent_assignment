"""In-process invoice worker: claims invoices waiting to be matched (SKIP LOCKED).

Separate from the intake worker so a slow agent run never holds up intake.
Restart-safe: invoices left MATCHING or AGENT_RUNNING go back to the queue on start.
"""

import asyncio
import logging

from app.config import settings
from app.database import AsyncSessionLocal
from app.invoicing import runner

log = logging.getLogger(__name__)


class InvoiceWorker:
    def __init__(self, concurrency: int | None = None):
        self.concurrency = concurrency or settings.invoice_worker_concurrency
        self._tasks: list[asyncio.Task] = []
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()

    def notify(self) -> None:
        self._wake.set()

    async def start(self) -> None:
        async with AsyncSessionLocal() as s:
            n = await runner.reset_interrupted(s)
        if n:
            log.info("Re-queued %d interrupted invoice(s)", n)
        self._tasks = [asyncio.create_task(self._loop(i), name=f"invoice-worker-{i}") for i in range(self.concurrency)]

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
                    invoice_id = await runner.claim_next(s)
                if invoice_id is None:
                    self._wake.clear()
                    try:
                        await asyncio.wait_for(self._wake.wait(), timeout=settings.worker_poll_seconds * 2)
                    except asyncio.TimeoutError:
                        pass
                    continue
                await runner.process_invoice(invoice_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Invoice worker %d loop error", n)
                await asyncio.sleep(2)


invoice_worker = InvoiceWorker()
