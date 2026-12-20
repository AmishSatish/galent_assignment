"""A missing parent fails at once unless it is still queued (same upload or an earlier one)."""

import asyncio

from app.config import settings
from app.ingestion import pipeline
from app.ingestion.persistence.handlers import DependencyMissing


class FakeRun:
    def __init__(self, attempt: int):
        self.attempt = attempt
        self.steps, self.finished = [], None

    async def step(self, **kw):
        self.steps.append(kw)

    async def finish(self, status, remarks, **kw):
        self.finished = (status, remarks, kw)


def run(attempt: int, queued: bool, parent_type: str = "SUPPLIER") -> FakeRun:
    r = FakeRun(attempt)
    exc = DependencyMissing("supplier SUP-404", parent_type, "supplier_code", "SUP-404")
    asyncio.run(pipeline._wait_or_fail(r, "PO", exc, queued))
    return r


def test_never_sent_parent_fails_on_first_attempt():
    r = run(1, queued=False)
    status, remarks, kw = r.finished
    assert status == "FAILED" and not r.steps
    assert remarks.startswith("Missing supplier SUP-404") and "template: New supplier" in remarks
    assert kw["audits"][0]["action"] == "DEPENDENCY_MISSING"
    assert kw["audits"][0]["details"]["was_queued"] is False


def test_queued_parent_waits():
    r = run(1, queued=True)
    assert r.finished is None
    step = r.steps[0]
    assert step["processing_status"] == "PENDING"
    assert step["audits"][0]["action"] == "DEPENDENCY_WAIT"


def test_queued_parent_gives_up_after_the_attempt_limit():
    r = run(settings.max_dependency_attempts, queued=True)
    status, remarks, _ = r.finished
    assert status == "FAILED" and "still queued" in remarks


def test_unknown_parent_type_still_fails_with_plain_message():
    r = run(1, queued=False, parent_type=None)
    assert r.finished[0] == "FAILED" and "template" not in r.finished[1]
