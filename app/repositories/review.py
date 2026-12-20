"""Human review actions on held records. Every action needs a reviewer name and a note,
is written to audit_logs as a HUMAN actor with before/after values, and is never undone
silently (reversing one is a new action)."""

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import IncomingRecord, RiskSignal
from app.repositories import audit
from app.repositories.signals import refresh_risk_level


def _state(r: IncomingRecord) -> dict:
    return {"processing_status": r.processing_status, "guardrail_status": r.guardrail_status,
            "review_reason": r.review_reason}


async def _load(s: AsyncSession, record_id: UUID) -> IncomingRecord:
    rec = await s.get(IncomingRecord, record_id, with_for_update=True)
    if rec is None:
        raise LookupError("record not found")
    return rec


async def _close_signals(s: AsyncSession, record_id: UUID, codes: set[str] | None, reviewer: str, note: str) -> int:
    """Signals on a record are settled by the person's decision on it (codes=None: all of them)."""
    q = select(RiskSignal).where(RiskSignal.record_id == record_id, RiskSignal.status == "OPEN")
    if codes is not None:
        q = q.where(RiskSignal.signal_code.in_(codes))
    rows = (await s.execute(q)).scalars().all()
    for sig in rows:
        sig.status = "ACKNOWLEDGED"
        sig.reviewed_by = reviewer
        sig.review_note = f"Closed by review decision: {note}"
        sig.reviewed_at = datetime.now(timezone.utc)
    return len(rows)


async def guardrail_review(s: AsyncSession, record_id: UUID, *, decision: str, reviewer: str, note: str) -> IncomingRecord:
    rec = await _load(s, record_id)
    if rec.processing_status != "REVIEW_REQUIRED" or rec.review_reason != "GUARDRAIL_UNCERTAIN":
        raise ValueError("record is not waiting for a guardrail review")
    before = _state(rec)
    details = dict(rec.guardrail_details or {})
    human = {"decision": decision, "reviewer": reviewer, "note": note}
    details["human_review"] = human
    if decision == "RELEASE":
        details["decision"] = {**(details.get("decision") or {}), "decision": "PASS", "decided_by": "HUMAN",
                               "reason": f"Released by {reviewer}: {note}"}
        rec.guardrail_status = "PASSED"
        rec.processing_status = "PENDING"
        rec.processing_remarks = f"Released by {reviewer}; continuing the pipeline"
        rec.next_attempt_at = None
        rec.attempt_count = 0
    else:
        details["decision"] = {**(details.get("decision") or {}), "decision": "REJECT", "decided_by": "HUMAN",
                               "reason": f"Rejected by {reviewer}: {note}"}
        rec.guardrail_status = "FAILED"
        rec.processing_status = "REJECTED"
        rec.processing_remarks = f"Rejected by {reviewer}: {note}"
    rec.guardrail_details = details
    rec.review_reason = None
    closed = await _close_signals(s, rec.record_id, None, reviewer, note)
    audit.add(s, action=f"GUARDRAIL_REVIEW_{decision}", actor_type=audit.HUMAN, actor_id=reviewer,
              record_id=rec.record_id, trace_id=rec.trace_id, details={"note": note, "signals_closed": closed},
              before=before, after=_state(rec))
    await refresh_risk_level(s, rec.record_id)
    return rec


async def duplicate_review(s: AsyncSession, record_id: UUID, *, decision: str, reviewer: str, note: str) -> IncomingRecord:
    rec = await _load(s, record_id)
    if rec.processing_status != "REVIEW_REQUIRED" or rec.review_reason != "POSSIBLE_DUPLICATE":
        raise ValueError("record is not waiting for a duplicate review")
    before = _state(rec)
    review = dict(rec.review_details or {})
    review["human_review"] = {"decision": decision, "reviewer": reviewer, "note": note}
    if decision == "NOT_DUPLICATE":
        review["duplicate_cleared"] = True
        rec.processing_status = "PENDING"
        rec.processing_remarks = f"Cleared as not a duplicate by {reviewer}; continuing the pipeline"
        rec.next_attempt_at = None
        rec.attempt_count = 0
    else:
        rec.processing_status = "REJECTED"
        rec.processing_remarks = f"Confirmed duplicate by {reviewer}: {note}"
    rec.review_details = review
    rec.review_reason = None
    closed = await _close_signals(s, rec.record_id, None, reviewer, note)
    audit.add(s, action=f"DUPLICATE_REVIEW_{decision}", actor_type=audit.HUMAN, actor_id=reviewer,
              record_id=rec.record_id, trace_id=rec.trace_id, details={"note": note, "signals_closed": closed},
              before=before, after=_state(rec))
    await refresh_risk_level(s, rec.record_id)
    return rec


REPROCESSABLE = {"FAILED", "REVIEW_REQUIRED", "REJECTED"}   # REJECTED: restarted from the Processed tab


async def reprocess(s: AsyncSession, record_id: UUID, *, reviewer: str, note: str) -> IncomingRecord:
    rec = await _load(s, record_id)
    if rec.processing_status not in REPROCESSABLE:
        raise ValueError(f"only failed, rejected or held records can be reprocessed (this one is {rec.processing_status.lower()})")
    if rec.review_reason in ("MASTER_DATA_CHANGE", "EXTERNAL_MASTER_DATA"):
        raise ValueError("master-data changes wait for the Phase 2 approval flow and cannot be reprocessed")
    if rec.raw_payload and isinstance(rec.raw_payload, dict) and "_unparsed_text" in rec.raw_payload:
        raise ValueError("unparseable input cannot be reprocessed")
    before = _state(rec)
    if rec.guardrail_status != "PASSED":
        rec.guardrail_status = "PENDING"
    if rec.review_details and rec.review_details.get("dismissed"):
        rec.review_details = {k: v for k, v in rec.review_details.items() if k != "dismissed"}
    rec.processing_status = "PENDING"
    rec.review_reason = None
    rec.classification_details = None
    rec.attempt_count = 0
    rec.next_attempt_at = None
    rec.processing_remarks = f"Reprocess requested by {reviewer}"
    audit.add(s, action="REPROCESS_REQUESTED", actor_type=audit.HUMAN, actor_id=reviewer, record_id=rec.record_id,
              trace_id=rec.trace_id, details={"note": note}, before=before, after=_state(rec))
    return rec


async def dismiss_failed(s: AsyncSession, record_id: UUID, *, reviewer: str, note: str) -> IncomingRecord:
    """Take a FAILED record off the Failed list: seen, nothing to redo (e.g. a test or a superseded upload).
    The record keeps its status and everything stays in the audit log."""
    rec = await _load(s, record_id)
    if rec.processing_status != "FAILED":
        raise ValueError(f"only FAILED records can be dismissed (this one is {rec.processing_status})")
    review = dict(rec.review_details or {})
    if review.get("dismissed"):
        raise ValueError("already dismissed")
    review["dismissed"] = {"by": reviewer, "note": note, "at": datetime.now(timezone.utc).isoformat()}
    rec.review_details = review
    closed = await _close_signals(s, rec.record_id, None, reviewer, note)
    audit.add(s, action="RECORD_DISMISSED", actor_type=audit.HUMAN, actor_id=reviewer, record_id=rec.record_id,
              trace_id=rec.trace_id, details={"note": note, "signals_closed": closed})
    await refresh_risk_level(s, rec.record_id)
    return rec
