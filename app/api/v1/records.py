"""Records, batches, audit trails, risk signals and the review queue."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.ingestion.worker import worker
from app.models import IncomingRecord
from app.repositories import pipeline_trace, records as records_repo, review as review_repo, signals as signals_repo

router = APIRouter(tags=["records"])


class HumanAction(BaseModel):
    reviewer: str = Field(min_length=1, max_length=100, description="Name of the person taking the action")
    note: str = Field(min_length=3, max_length=2000, description="Why (required for the audit trail)")


class GuardrailReview(HumanAction):
    decision: Literal["RELEASE", "REJECT"]


class DuplicateReview(HumanAction):
    decision: Literal["NOT_DUPLICATE", "CONFIRM_DUPLICATE"]


class SignalReview(HumanAction):
    action: Literal["ACKNOWLEDGE", "DISMISS"]


@router.get("/intake/batches")
async def recent_batches(channel: str = Query(..., pattern="^(INTERNAL|EXTERNAL)$"),
                         limit: int = Query(20, ge=1, le=100), db: AsyncSession = Depends(get_db)):
    """Latest uploads on a channel, from any source (screen, seed script, generator)."""
    return {"channel": channel, "batches": await records_repo.recent_batches(db, channel, limit)}


@router.get("/intake/batches/{batch_id}")
async def batch(batch_id: UUID, db: AsyncSession = Depends(get_db)):
    items, _, total = await records_repo.list_records(db, batch_id=batch_id, limit=1000)
    done = sum(1 for i in items if i["processing_status"] in records_repo.FINAL_STATUSES)
    actions = await records_repo.last_actions(db, [UUID(i["record_id"]) for i in items])
    for i in items:
        i["last_action"] = actions.get(i["record_id"])
    return {"batch_id": str(batch_id), "total": total, "finished": done, "records": items,
            "copies": await records_repo.batch_copies(db, batch_id)}


@router.get("/records")
async def list_records(
    status: str | None = None, type: str | None = None, channel: Literal["INTERNAL", "EXTERNAL"] | None = None,
    risk: str | None = None, review_reason: str | None = None, date_from: datetime | None = None,
    date_to: datetime | None = None, updated_since: datetime | None = None, cursor: str | None = None,
    limit: int = Query(50, ge=1, le=200), db: AsyncSession = Depends(get_db),
):
    items, next_cursor, total = await records_repo.list_records(
        db, status=status, record_type=type, channel=channel, risk=risk, review_reason=review_reason,
        date_from=date_from, date_to=date_to, updated_since=updated_since, cursor=cursor, limit=limit)
    return {"items": items, "next_cursor": next_cursor, "total": total,
            "server_time": datetime.now().astimezone().isoformat()}


@router.get("/records/{record_id}")
async def record_detail(record_id: UUID, audit_since: datetime | None = None, db: AsyncSession = Depends(get_db)):
    rec = await db.get(IncomingRecord, record_id)
    if rec is None:
        raise HTTPException(404, "Record not found")
    sigs, _ = await signals_repo.list_signals(db, record_id=record_id, limit=200)
    trail = await records_repo.audit_trail(db, record_id, since=audit_since)
    return {
        **records_repo.summary(rec, sorted({s.signal_code for s in sigs if s.status == "OPEN"})),
        "raw_payload": rec.raw_payload,
        "guardrail_details": rec.guardrail_details,
        "classification_details": rec.classification_details,
        "review_details": rec.review_details,
        "content_hash": rec.content_hash,
        "signals": [signals_repo.to_dict(s) for s in sigs],
        "audit_trail": trail,
        "invoice_case": await _invoice_case(db, record_id),
        "pipeline": None if audit_since else await pipeline_trace.for_record(db, record_id, trail),
    }


async def _invoice_case(db: AsyncSession, record_id: UUID) -> dict | None:
    """The invoice this record created, with its latest proposal (for the Activity drawer)."""
    from sqlalchemy import select

    from app.models import AgentDecision, Invoice
    inv = (await db.execute(select(Invoice).where(Invoice.source_record_id == record_id).limit(1))).scalar_one_or_none()
    if inv is None:
        return None
    d = (await db.execute(select(AgentDecision).where(AgentDecision.invoice_id == inv.invoice_id)
                          .order_by(AgentDecision.created_at.desc()).limit(1))).scalar_one_or_none()
    res = inv.match_result or {}
    return {
        "invoice_id": str(inv.invoice_id), "invoice_number": inv.invoice_number, "status": inv.status,
        "match_status": inv.match_status, "failed_checks": (res.get("summary") or {}).get("failed", 0),
        "approved_amount": str(inv.approved_amount) if inv.approved_amount is not None else None,
        "hold_reason": inv.hold_reason,
        "decision": {"action": d.recommended_action, "label": d.review_label, "decided_by": d.decided_by,
                     "status": d.status, "amount": str(d.proposed_payable_amount) if d.proposed_payable_amount is not None else None}
        if d else None,
    }


async def _act(db: AsyncSession, fn, *args, **kwargs):
    try:
        rec = await fn(db, *args, **kwargs)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    await db.commit()
    if rec.processing_status == "PENDING":
        worker.notify()
    return records_repo.summary(rec)


@router.post("/records/{record_id}/reprocess")
async def reprocess(record_id: UUID, body: HumanAction, db: AsyncSession = Depends(get_db)):
    return await _act(db, review_repo.reprocess, record_id, reviewer=body.reviewer, note=body.note)


@router.post("/records/{record_id}/dismiss")
async def dismiss(record_id: UUID, body: HumanAction, db: AsyncSession = Depends(get_db)):
    """Take a failed record off the Failed list (nothing to redo). It stays FAILED and fully audited."""
    return await _act(db, review_repo.dismiss_failed, record_id, reviewer=body.reviewer, note=body.note)


@router.post("/records/{record_id}/guardrail-review")
async def guardrail_review(record_id: UUID, body: GuardrailReview, db: AsyncSession = Depends(get_db)):
    return await _act(db, review_repo.guardrail_review, record_id, decision=body.decision,
                      reviewer=body.reviewer, note=body.note)


@router.post("/records/{record_id}/duplicate-review")
async def duplicate_review(record_id: UUID, body: DuplicateReview, db: AsyncSession = Depends(get_db)):
    return await _act(db, review_repo.duplicate_review, record_id, decision=body.decision,
                      reviewer=body.reviewer, note=body.note)


@router.get("/risk-signals")
async def risk_signals(code: str | None = None, severity: str | None = None, status: str | None = None,
                       limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
                       db: AsyncSession = Depends(get_db)):
    rows, total = await signals_repo.list_signals(db, code=code, severity=severity, status=status,
                                                  limit=limit, offset=offset)
    return {"items": [signals_repo.to_dict(s) for s in rows], "total": total}


@router.post("/risk-signals/{signal_id}/review")
async def review_signal(signal_id: UUID, body: SignalReview, db: AsyncSession = Depends(get_db)):
    try:
        sig = await signals_repo.review(db, signal_id, action=body.action, reviewer=body.reviewer, note=body.note)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    # A signal can block an invoice's approval: once it is settled, match the open invoice again.
    from app.invoicing.cases import OPEN_STATUSES
    from app.models import Invoice
    from sqlalchemy import update
    rematched = (await db.execute(update(Invoice).where(
        Invoice.source_record_id == sig.record_id, Invoice.status.in_(OPEN_STATUSES),
        Invoice.processing_status.in_(["DONE", "WAITING"])).values(processing_status="PENDING"))).rowcount or 0
    await db.commit()
    if rematched:
        from app.invoicing.worker import invoice_worker
        invoice_worker.notify()
    return {**signals_repo.to_dict(sig), "invoice_rematched": bool(rematched)}


@router.get("/review-queue")
async def review_queue(db: AsyncSession = Depends(get_db)):
    alerts = await records_repo.orphan_alerts(db)
    guardrail = await records_repo.review_items(db, "GUARDRAIL_UNCERTAIN")
    for g in guardrail:   # a failed model call is a system problem, not the model being unsure
        g["ai_unavailable"] = bool(g.get("processing_remarks") and "failed (" in g["processing_remarks"]
                                   and g["processing_remarks"].startswith("Guardrail:"))
    return {
        "guardrail": guardrail,
        "failed": await records_repo.failed_items(db),
        "master_data": (await records_repo.review_items(db, "MASTER_DATA_CHANGE"))
                       + (await records_repo.review_items(db, "EXTERNAL_MASTER_DATA")),
        "duplicates": await records_repo.review_items(db, "POSSIBLE_DUPLICATE"),
        "extraction": await records_repo.review_items(db, "EXTRACTION_INCOMPLETE"),
        "alerts": alerts,
    }


@router.get("/review-queue/processed")
async def review_processed(db: AsyncSession = Depends(get_db)):
    """What a person settled in the last 30 days: documents here, invoice cases at /invoice-cases?view=processed."""
    return {"records": await records_repo.processed_items(db)}


@router.get("/stats")
async def stats(db: AsyncSession = Depends(get_db)):
    from app.invoicing.cases import counts as invoice_counts
    return {**await records_repo.counts(db), "invoices_awaiting": (await invoice_counts(db))["awaiting_decision"],
            "failed_open": len(await records_repo.failed_items(db)), "alerts_open": len(await records_repo.orphan_alerts(db))}
