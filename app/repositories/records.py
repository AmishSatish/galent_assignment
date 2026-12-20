"""incoming_records: intake inserts, the work queue, and dashboard queries."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, case, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog, IncomingRecord, RiskSignal

FINAL_STATUSES = {"PROCESSED", "IRRELEVANT", "REJECTED", "FAILED", "REVIEW_REQUIRED"}


async def insert_record(
    session: AsyncSession, *, raw_payload: Any, content_hash: str, channel: str, batch_id: UUID,
    source_filename: str | None, trace_id: str, priority: int, processing_status: str = "PENDING",
    guardrail_status: str = "PENDING", remarks: str | None = None, guardrail_details: dict | None = None,
) -> tuple[UUID, bool]:
    """Insert unless an identical document already came through this channel.

    Returns (record_id, created). On a duplicate, record_id is the original record.
    """
    stmt = (
        insert(IncomingRecord)
        .values(
            raw_payload=raw_payload, record_type="UNKNOWN", content_hash=content_hash,
            source_channel=channel, batch_id=batch_id, source_filename=source_filename, trace_id=trace_id,
            priority=priority, processing_status=processing_status, guardrail_status=guardrail_status,
            processing_remarks=remarks, guardrail_details=guardrail_details,
        )
        .on_conflict_do_nothing(index_elements=["content_hash"])
        .returning(IncomingRecord.record_id)
    )
    new_id = (await session.execute(stmt)).scalar_one_or_none()
    if new_id is not None:
        return new_id, True
    existing = (await session.execute(
        select(IncomingRecord.record_id).where(IncomingRecord.content_hash == content_hash)
    )).scalar_one()
    return existing, False


async def claim_next(session: AsyncSession) -> UUID | None:
    """Claim one due PENDING record (parents first) without blocking other workers."""
    row = (await session.execute(text("""
        UPDATE incoming_records SET processing_status = 'PROCESSING'
        WHERE record_id = (
            SELECT record_id FROM incoming_records
            WHERE processing_status = 'PENDING'
              AND (next_attempt_at IS NULL OR next_attempt_at <= NOW())
            ORDER BY priority, ingested_at
            FOR UPDATE SKIP LOCKED
            LIMIT 1
        )
        RETURNING record_id
    """))).scalar_one_or_none()
    await session.commit()
    return row


async def reset_interrupted(session: AsyncSession) -> int:
    """Records left PROCESSING by a crash or restart go back to the queue."""
    result = await session.execute(
        update(IncomingRecord).where(IncomingRecord.processing_status == "PROCESSING")
        .values(processing_status="PENDING")
    )
    await session.commit()
    return result.rowcount or 0


async def pending_internal_with(session: AsyncSession, key: str, value: str,
                                document_type: str | None = None, exclude: UUID | None = None) -> bool:
    """Is an ERP record carrying this key (e.g. po_number) queued or being processed right now?

    `document_type` narrows it to the parent's own type: a queued contact also carries a
    supplier_code, but only a queued SUPPLIER can create the supplier.
    """
    q = select(func.count()).select_from(IncomingRecord).where(
        IncomingRecord.source_channel == "INTERNAL",
        IncomingRecord.processing_status.in_(["PENDING", "PROCESSING"]),
        IncomingRecord.raw_payload[key].astext == value,
    )
    if document_type:
        q = q.where(IncomingRecord.raw_payload["document_type"].astext == document_type)
    if exclude:
        q = q.where(IncomingRecord.record_id != exclude)
    return (await session.execute(q)).scalar_one() > 0


def summary(r: IncomingRecord, signal_codes: list[str] | None = None) -> dict:
    g = r.guardrail_details or {}
    c = r.classification_details or {}
    return {
        "record_id": str(r.record_id),
        "batch_id": str(r.batch_id) if r.batch_id else None,
        "source_filename": r.source_filename,
        "source_channel": r.source_channel,
        "record_type": r.record_type,
        "guardrail_status": r.guardrail_status,
        "processing_status": r.processing_status,
        "processing_remarks": r.processing_remarks,
        "review_reason": r.review_reason,
        "risk_level": r.risk_level,
        "signal_codes": signal_codes or [],
        "decided_by": (g.get("decision") or {}).get("decided_by"),
        "classification_method": c.get("method"),
        "attempt_count": r.attempt_count,
        "next_attempt_at": r.next_attempt_at.isoformat() if r.next_attempt_at else None,
        "ingested_at": r.ingested_at.isoformat() if r.ingested_at else None,
        "processed_at": r.processed_at.isoformat() if r.processed_at else None,
        "updated_at": r.updated_at.isoformat() if r.updated_at else None,
        "trace_id": r.trace_id,
    }


async def _signal_codes(session: AsyncSession, ids: list[UUID]) -> dict[UUID, list[str]]:
    if not ids:
        return {}
    rows = (await session.execute(
        select(RiskSignal.record_id, RiskSignal.signal_code)
        .where(RiskSignal.record_id.in_(ids), RiskSignal.status == "OPEN")
    )).all()
    out: dict[UUID, list[str]] = {}
    for rid, code in rows:
        out.setdefault(rid, [])
        if code not in out[rid]:
            out[rid].append(code)
    return out


async def list_records(
    session: AsyncSession, *, status: str | None = None, record_type: str | None = None,
    channel: str | None = None, risk: str | None = None, review_reason: str | None = None,
    batch_id: UUID | None = None, date_from: datetime | None = None,
    date_to: datetime | None = None, updated_since: datetime | None = None, cursor: str | None = None,
    limit: int = 50,
) -> tuple[list[dict], str | None, int]:
    """Paged list, newest first. Cursor = '<ingested_at iso>|<record_id>' (keyset paging).
    With updated_since: rows changed after that time (live polling), no paging."""
    q = select(IncomingRecord)
    conds = []
    if status:
        conds.append(IncomingRecord.processing_status.in_(status.split(",")))
    if record_type:
        conds.append(IncomingRecord.record_type.in_(record_type.split(",")))
    if channel:
        conds.append(IncomingRecord.source_channel == channel)
    if risk:
        conds.append(IncomingRecord.risk_level.in_(risk.split(",")))
    if review_reason:
        conds.append(IncomingRecord.review_reason.in_(review_reason.split(",")))
    if batch_id:
        conds.append(IncomingRecord.batch_id == batch_id)
    if date_from:
        conds.append(IncomingRecord.ingested_at >= date_from)
    if date_to:
        conds.append(IncomingRecord.ingested_at <= date_to)
    if conds:
        q = q.where(and_(*conds))

    total = (await session.execute(select(func.count()).select_from(q.subquery()))).scalar_one()

    if updated_since:
        q = q.where(IncomingRecord.updated_at > updated_since).order_by(IncomingRecord.updated_at).limit(500)
    else:
        if cursor:
            ts, rid = cursor.split("|", 1)
            ts_dt = datetime.fromisoformat(ts)
            q = q.where(or_(IncomingRecord.ingested_at < ts_dt,
                            and_(IncomingRecord.ingested_at == ts_dt, IncomingRecord.record_id < UUID(rid))))
        q = q.order_by(IncomingRecord.ingested_at.desc(), IncomingRecord.record_id.desc()).limit(limit + 1)

    rows = list((await session.execute(q)).scalars().all())
    next_cursor = None
    if not updated_since and len(rows) > limit:
        rows = rows[:limit]
        last = rows[-1]
        next_cursor = f"{last.ingested_at.isoformat()}|{last.record_id}"
    codes = await _signal_codes(session, [r.record_id for r in rows])
    cases_by = await case_status(session, [r.record_id for r in rows])
    return [{**summary(r, codes.get(r.record_id)), "case": cases_by.get(r.record_id)} for r in rows], next_cursor, total


async def case_status(session: AsyncSession, ids: list[UUID]) -> dict[UUID, dict]:
    """The invoice case each record created (latest), so lists show where the case stands, not just intake."""
    if not ids:
        return {}
    from app.models import Invoice
    rows = (await session.execute(
        select(Invoice.source_record_id, Invoice.invoice_id, Invoice.invoice_number, Invoice.status,
               Invoice.match_status, Invoice.processing_status)
        .where(Invoice.source_record_id.in_(ids)).order_by(Invoice.source_record_id, Invoice.created_at.desc())
        .distinct(Invoice.source_record_id))).all()
    return {r.source_record_id: {"invoice_id": str(r.invoice_id), "invoice_number": r.invoice_number, "status": r.status,
                                 "match_status": r.match_status, "processing_status": r.processing_status} for r in rows}


# Actions by which a person settles a record (not an invoice case).
SETTLING_ACTIONS = ("GUARDRAIL_REVIEW_RELEASE", "GUARDRAIL_REVIEW_REJECT", "DUPLICATE_REVIEW_NOT_DUPLICATE",
                    "DUPLICATE_REVIEW_CONFIRM_DUPLICATE", "RECORD_DISMISSED", "REPROCESS_REQUESTED",
                    "RISK_SIGNAL_ACKNOWLEDGED", "RISK_SIGNAL_DISMISSED")


async def processed_items(session: AsyncSession, days: int = 30, limit: int = 200) -> list[dict]:
    """Records a person settled in the last `days` days that are not waiting again: newest first,
    with the person's last action. Invoices themselves are listed by the invoice-case view."""
    from datetime import timedelta
    latest = (select(AuditLog.record_id, AuditLog.action, AuditLog.actor_id, AuditLog.details, AuditLog.created_at)
              .where(AuditLog.action.in_(SETTLING_ACTIONS), AuditLog.record_id.is_not(None),
                     AuditLog.created_at >= func.now() - timedelta(days=days))
              .distinct(AuditLog.record_id).order_by(AuditLog.record_id, AuditLog.created_at.desc()).subquery())
    rows = (await session.execute(
        select(IncomingRecord, latest.c.action, latest.c.actor_id, latest.c.details, latest.c.created_at)
        .join(latest, latest.c.record_id == IncomingRecord.record_id)
        .where(IncomingRecord.processing_status.notin_(("REVIEW_REQUIRED", "PENDING", "PROCESSING")),
               ~and_(IncomingRecord.processing_status == "FAILED",
                     or_(IncomingRecord.review_details.is_(None), ~IncomingRecord.review_details.has_key("dismissed"))))
        .order_by(latest.c.created_at.desc()).limit(limit))).all()
    out = []
    for r, action, by, details, at in rows:
        item = summary(r)
        item["last_action"] = {"action": action, "by": by, "note": (details or {}).get("note"),
                               "at": at.isoformat() if at else None}
        item["can_reprocess"] = r.processing_status in ("REJECTED", "FAILED") and \
            r.review_reason not in ("MASTER_DATA_CHANGE", "EXTERNAL_MASTER_DATA")
        out.append(item)
    return out


async def counts(session: AsyncSession) -> dict:
    by_status = dict((await session.execute(
        select(IncomingRecord.processing_status, func.count()).group_by(IncomingRecord.processing_status)
    )).all())
    by_reason = dict((await session.execute(
        select(IncomingRecord.review_reason, func.count())
        .where(IncomingRecord.processing_status == "REVIEW_REQUIRED", IncomingRecord.review_reason.isnot(None))
        .group_by(IncomingRecord.review_reason)
    )).all())
    open_signals = (await session.execute(
        select(func.count()).select_from(RiskSignal).where(RiskSignal.status == "OPEN")
    )).scalar_one()
    return {"by_status": by_status, "review_by_reason": by_reason, "open_signals": open_signals}


async def review_items(session: AsyncSession, reason: str, limit: int = 100) -> list[dict]:
    """Records waiting for a person, riskiest first, then oldest."""
    rank = case({"HIGH": 0, "MEDIUM": 1, "LOW": 2}, value=IncomingRecord.risk_level, else_=3)
    rows = list((await session.execute(
        select(IncomingRecord)
        .where(IncomingRecord.processing_status == "REVIEW_REQUIRED", IncomingRecord.review_reason == reason)
        .order_by(rank, IncomingRecord.updated_at).limit(limit)
    )).scalars().all())
    codes = await _signal_codes(session, [r.record_id for r in rows])
    out = []
    for r in rows:
        item = summary(r, codes.get(r.record_id))
        item["review_details"] = r.review_details
        item["held_because"] = (r.review_details or {}).get("held_because") or r.processing_remarks
        out.append(item)
    return out


async def failed_items(session: AsyncSession, limit: int = 200) -> list[dict]:
    """FAILED records nobody has dismissed: ERP data errors to fix and resend, or pipeline errors."""
    from app.repositories.overview import PROBLEM_LABEL, _latest_invoice_match, _problem_expr, problem_detail
    prob = _problem_expr(_latest_invoice_match()).label("problem")
    rows = (await session.execute(
        select(IncomingRecord, prob)
        .where(IncomingRecord.processing_status == "FAILED",
               or_(IncomingRecord.review_details.is_(None), ~IncomingRecord.review_details.has_key("dismissed")))
        .order_by(IncomingRecord.updated_at.desc()).limit(limit)
    )).all()
    codes = await _signal_codes(session, [r.record_id for r, _ in rows])
    out = []
    for r, code in rows:
        item = summary(r, codes.get(r.record_id))
        item["problem"] = {"code": code, "label": PROBLEM_LABEL.get(code, code),
                           "detail": problem_detail(code, r.processing_remarks, [])} if code else None
        item["held_because"] = r.processing_remarks
        out.append(item)
    return out


async def orphan_alerts(session: AsyncSession, limit: int = 200) -> list[dict]:
    """Open medium/high risk signals that no open case will settle: the record went through
    (processed, rejected, irrelevant) and has no invoice waiting for a person. Low signals are
    information only and never need acknowledging."""
    from app.models import Invoice
    open_invoice = (select(Invoice.invoice_id).where(
        Invoice.source_record_id == RiskSignal.record_id,
        Invoice.status.in_(("AWAITING_APPROVAL", "ON_HOLD", "AWAITING_CORRECTION"))).exists())
    rows = (await session.execute(
        select(RiskSignal, IncomingRecord)
        .join(IncomingRecord, IncomingRecord.record_id == RiskSignal.record_id)
        .where(RiskSignal.status == "OPEN", RiskSignal.severity.in_(("HIGH", "MEDIUM")),
               IncomingRecord.processing_status.notin_(("REVIEW_REQUIRED", "PENDING", "PROCESSING")),
               ~and_(IncomingRecord.processing_status == "FAILED",
                     or_(IncomingRecord.review_details.is_(None), ~IncomingRecord.review_details.has_key("dismissed"))),
               ~open_invoice)
        .order_by(case({"HIGH": 0, "MEDIUM": 1}, value=RiskSignal.severity, else_=2), RiskSignal.created_at.desc())
        .limit(limit)
    )).all()
    from app.repositories.signals import to_dict
    return [{**to_dict(sig), "record_type": rec.record_type, "source_filename": rec.source_filename,
             "source_channel": rec.source_channel, "processing_status": rec.processing_status,
             "risk_level": rec.risk_level, "updated_at": sig.created_at.isoformat() if sig.created_at else None}
            for sig, rec in rows]


async def audit_trail(session: AsyncSession, record_id: UUID, since: datetime | None = None) -> list[dict]:
    q = select(AuditLog).where(AuditLog.record_id == record_id)
    if since:
        q = q.where(AuditLog.created_at > since)
    rows = (await session.execute(q.order_by(AuditLog.created_at))).scalars().all()
    return [{
        "audit_id": str(a.audit_id), "action": a.action, "actor_type": a.actor_type, "actor_id": a.actor_id,
        "details": a.details, "before_value": a.before_value, "after_value": a.after_value,
        "trace_id": a.trace_id, "created_at": a.created_at.isoformat() if a.created_at else None,
        "retain_until": a.retain_until.isoformat() if a.retain_until else None,
    } for a in rows]


async def last_actions(session: AsyncSession, ids: list[UUID]) -> dict[str, str]:
    """Latest audit action per record: tells the intake screen which pipeline step a record is on."""
    if not ids:
        return {}
    rows = (await session.execute(
        select(AuditLog.record_id, AuditLog.action)
        .where(AuditLog.record_id.in_(ids))
        .distinct(AuditLog.record_id)
        .order_by(AuditLog.record_id, AuditLog.created_at.desc())
    )).all()
    return {str(rid): action for rid, action in rows}


async def recent_batches(session: AsyncSession, channel: str, limit: int = 20) -> list[dict]:
    """The latest uploads on a channel, newest first, with outcome counts.

    A batch is the batch_id on its records. Exact copies create no record (they are logged against
    the original as DUPLICATE_SUBMISSION), so they are counted from the audit log; an upload made
    only of copies appears through that log alone.
    """
    rec_rows = (await session.execute(text("""
        SELECT batch_id::text AS batch_id, MIN(ingested_at) AS sent, COUNT(*) AS documents,
               COUNT(*) FILTER (WHERE processing_status = 'PROCESSED') AS processed,
               COUNT(*) FILTER (WHERE processing_status IN ('FAILED', 'REJECTED')) AS failed,
               COUNT(*) FILTER (WHERE processing_status = 'REVIEW_REQUIRED') AS held,
               COUNT(*) FILTER (WHERE processing_status = 'IRRELEVANT') AS irrelevant,
               COUNT(*) FILTER (WHERE processing_status IN ('PENDING', 'PROCESSING')) AS waiting,
               ARRAY_AGG(DISTINCT source_filename) AS files
        FROM incoming_records
        WHERE source_channel = :channel AND batch_id IS NOT NULL
        GROUP BY batch_id ORDER BY MIN(ingested_at) DESC LIMIT :limit
    """), {"channel": channel, "limit": limit})).mappings().all()
    dup_rows = (await session.execute(text("""
        SELECT details->>'batch_id' AS batch_id, MIN(created_at) AS sent, COUNT(*) AS copies,
               ARRAY_AGG(DISTINCT details->>'filename') AS files
        FROM audit_logs
        WHERE action = 'DUPLICATE_SUBMISSION' AND details->>'channel' = :channel AND details ? 'batch_id'
        GROUP BY details->>'batch_id' ORDER BY MIN(created_at) DESC LIMIT :limit
    """), {"channel": channel, "limit": limit})).mappings().all()

    out: dict[str, dict] = {}
    for r in rec_rows:
        out[r["batch_id"]] = {**dict(r), "copies": 0, "files": [f for f in r["files"] if f]}
    for r in dup_rows:
        b = out.setdefault(r["batch_id"], {"batch_id": r["batch_id"], "sent": r["sent"], "documents": 0, "processed": 0,
                                            "failed": 0, "held": 0, "irrelevant": 0, "waiting": 0, "files": []})
        b["copies"] = r["copies"]
        b["sent"] = min(b["sent"], r["sent"])
        b["files"] = sorted(set(b["files"]) | {f for f in r["files"] if f})
    batches = sorted(out.values(), key=lambda b: b["sent"], reverse=True)[:limit]
    for b in batches:
        b["sent"] = b["sent"].isoformat()
        b["files"] = sorted(b["files"])
    return batches


async def batch_copies(session: AsyncSession, batch_id: UUID) -> list[dict]:
    """Exact copies submitted in a batch: which file, and the original record each one matched."""
    rows = (await session.execute(text("""
        SELECT a.record_id::text AS duplicate_of, a.details->>'filename' AS filename, a.created_at,
               r.record_type, r.processing_status AS original_status
        FROM audit_logs a LEFT JOIN incoming_records r ON r.record_id = a.record_id
        WHERE a.action = 'DUPLICATE_SUBMISSION' AND a.details->>'batch_id' = :batch
        ORDER BY a.created_at
    """), {"batch": str(batch_id)})).mappings().all()
    return [{**dict(r), "created_at": r["created_at"].isoformat()} for r in rows]
