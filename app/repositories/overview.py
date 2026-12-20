"""Read-only numbers for the Overview screen, plus the incoming-records feed.

Every record gets one `problem` code worked out from its status, review reason and remarks
(and, for invoices, the three-way-match outcome). The feed, the type x outcome matrix and the
"top problems" list all use the same code, so the three never disagree.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import Float, and_, case, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import AuditLog, IncomingRecord, Invoice, RiskSignal

# Every audit action that is one model call (or one agent run), and the job it did.
AI_JOBS = {
    "GUARDRAIL_STAGE1": "Guardrail screen",
    "GUARDRAIL_STAGE2": "Guardrail second look",
    "CLASSIFICATION_LLM": "Classification",
    "EXTRACTION_LLM": "Extraction",
    "AGENT_INVESTIGATED": "Exception agent",
}
LLM_ACTIONS = tuple(AI_JOBS)

# Chart / matrix buckets: outcome of a record, by its current status.
OUTCOME = {
    "PROCESSED": "processed", "REVIEW_REQUIRED": "held", "REJECTED": "rejected", "FAILED": "failed",
    "IRRELEVANT": "other", "PENDING": "in_progress", "PROCESSING": "in_progress",
}

PROBLEM_LABEL = {
    "AI_CALL_FAILED": "AI call failed",
    "GUARDRAIL_UNCERTAIN": "Guardrail unsure",
    "POSSIBLE_DUPLICATE": "Possible duplicate",
    "MASTER_DATA_CHANGE": "Master data change",
    "EXTERNAL_MASTER_DATA": "Master data from outside",
    "EXTRACTION_INCOMPLETE": "Incomplete extraction",
    "NEEDS_REVIEW": "Needs review",
    "SCHEMA_INVALID": "Schema validation failed",
    "MISSING_REFERENCE": "Missing reference",
    "DATA_CONFLICT": "Data conflict",
    "FAILED_OTHER": "Processing failed",
    "REJECTED_BY_PERSON": "Rejected by a person",
    "BLOCKED_BY_CODE": "Blocked by code checks",
    "UNREADABLE": "Unreadable input",
    "REJECTED_OTHER": "Rejected",
    "INVOICE_EXCEPTIONS": "Invoice exceptions",
    "AWAITING_RECEIPT": "Waiting for goods receipt",
}

AI_FAILED_REMARK = "Guardrail:%failed (%"

# Rough per-record cost of a re-run: a few Haiku calls, plus an Opus second look for some.
_REPROCESS_LOW_USD = Decimal("0.001")
_REPROCESS_HIGH_USD = Decimal("0.012")


def _latest_invoice_match():
    return (select(Invoice.match_status).where(Invoice.source_record_id == IncomingRecord.record_id)
            .order_by(Invoice.created_at.desc()).limit(1).scalar_subquery())


def _problem_expr(match_status):
    st, rm, rr = IncomingRecord.processing_status, IncomingRecord.processing_remarks, IncomingRecord.review_reason
    return case(
        (and_(st == "REVIEW_REQUIRED", rm.like(AI_FAILED_REMARK)), "AI_CALL_FAILED"),
        (st == "REVIEW_REQUIRED", func.coalesce(rr, "NEEDS_REVIEW")),
        (and_(st == "FAILED", rm.like("ERP schema validation failed%")), "SCHEMA_INVALID"),
        (and_(st == "FAILED", rm.like("Missing %")), "MISSING_REFERENCE"),
        (and_(st == "FAILED", rm.like("Data error:%")), "DATA_CONFLICT"),
        (st == "FAILED", "FAILED_OTHER"),
        (and_(st == "REJECTED", rm.like("Rejected by %")), "REJECTED_BY_PERSON"),
        (and_(st == "REJECTED", rm.like("Hard code checks failed%")), "BLOCKED_BY_CODE"),
        (and_(st == "REJECTED", rm.like("Rejected at intake%")), "UNREADABLE"),
        (st == "REJECTED", "REJECTED_OTHER"),
        (and_(st == "PROCESSED", match_status == "EXCEPTIONS"), "INVOICE_EXCEPTIONS"),
        (and_(st == "PROCESSED", match_status == "AWAITING_RECEIPT"), "AWAITING_RECEIPT"),
        else_=None,
    )


def ai_error_reason(error: str | None) -> str | None:
    """Short, human reason for a failed model call."""
    if not error:
        return None
    low = error.lower()
    if "credit balance" in low:
        return "Credit balance too low"
    if "rate limit" in low or "429" in low:
        return "Rate limited"
    if "timeout" in low or "timed out" in low:
        return "Timed out"
    if "authentication" in low or "api key" in low or "401" in low:
        return "API key rejected"
    if "overloaded" in low or "529" in low:
        return "API overloaded"
    return error.split(":", 1)[0][:60]


def _after(text: str, marker: str) -> str:
    i = text.find(marker)
    return text[i + len(marker):].strip() if i >= 0 else text


def _clip(text: str, n: int = 140) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def problem_detail(code: str | None, remarks: str | None, failed_checks: list[str]) -> str | None:
    r = remarks or ""
    if code is None:
        return None
    if code == "AI_CALL_FAILED":
        return ai_error_reason(_after(r, "failed (")) or "Model call failed"
    if code == "SCHEMA_INVALID":
        return _clip(_after(r, "failed:"))
    if code == "MISSING_REFERENCE":
        return _clip(r.split(":", 1)[0])
    if code == "DATA_CONFLICT":
        return _clip(_after(r, "Data error:"))
    if code == "BLOCKED_BY_CODE":
        return _clip(_after(r, "failed:"))
    if code == "UNREADABLE":
        return _clip(_after(r, "intake:"))
    if code == "INVOICE_EXCEPTIONS":
        return ", ".join(c.replace("_", " ").capitalize() for c in failed_checks) or None
    return _clip(r) if r else None


# ---------- AI usage ----------

async def _llm_usage(session: AsyncSession, since: datetime | None) -> dict:
    d = AuditLog.details
    cond = [AuditLog.action.in_(LLM_ACTIONS)]
    if since:
        cond.append(AuditLog.created_at >= since)
    # Flatten the JSON once in a subquery so the GROUP BY works on plain columns.
    base = select(
        AuditLog.action.label("action"),
        d["model"].astext.label("model"),
        func.nullif(d["error"].astext, "").label("error"),
        func.coalesce(cast(d["cost_usd"].astext, Float), 0.0).label("cost"),
        func.coalesce(cast(d["input_tokens"].astext, Float), 0.0).label("tin"),
        func.coalesce(cast(d["output_tokens"].astext, Float), 0.0).label("tout"),
        AuditLog.created_at.label("at"),
    ).where(*cond).subquery()
    is_failed = base.c.error.isnot(None)

    rows = (await session.execute(
        select(base.c.action, base.c.model, is_failed, func.count(), func.sum(base.c.cost),
               func.sum(base.c.tin), func.sum(base.c.tout))
        .group_by(base.c.action, base.c.model, is_failed)
    )).all()
    jobs: dict[tuple, dict] = {}
    tot = {"calls": 0, "ok": 0, "failed": 0, "cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0}
    for action, model, bad, n, c, i, o in rows:
        key = (action, model or "unknown")
        j = jobs.setdefault(key, {"job": AI_JOBS[action], "action": action, "model": model or "unknown",
                                  "ok": 0, "failed": 0, "cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0})
        j["failed" if bad else "ok"] += n
        j["cost_usd"] += float(c or 0)
        j["input_tokens"] += int(i or 0)
        j["output_tokens"] += int(o or 0)
        tot["calls"] += n
        tot["failed" if bad else "ok"] += n
        tot["cost_usd"] += float(c or 0)
        tot["input_tokens"] += int(i or 0)
        tot["output_tokens"] += int(o or 0)

    errs: dict[str, dict] = {}
    for err, n, last in (await session.execute(
        select(base.c.error, func.count(), func.max(base.c.at)).where(is_failed).group_by(base.c.error)
    )).all():
        reason = ai_error_reason(err) or "Unknown error"
        e = errs.setdefault(reason, {"reason": reason, "count": 0, "last_at": None})
        e["count"] += n
        if e["last_at"] is None or last > e["last_at"]:
            e["last_at"] = last

    order = list(AI_JOBS)
    by_job = sorted(jobs.values(), key=lambda j: (order.index(j["action"]), j["model"]))
    for j in by_job:
        j["cost_usd"] = round(j["cost_usd"], 6)
    tot["cost_usd"] = round(tot["cost_usd"], 6)
    last_ok = (await session.execute(select(func.max(base.c.at)).where(~is_failed))).scalar_one_or_none()
    return {**tot, "by_job": by_job, "last_success_at": last_ok.isoformat() if last_ok else None,
            "errors": [{**e, "last_at": e["last_at"].isoformat()} for e in sorted(errs.values(), key=lambda e: -e["count"])]}


# ---------- matrix + invoice cases ----------

async def _matrix(session: AsyncSession, since: datetime | None) -> dict:
    problem = _problem_expr(_latest_invoice_match()).label("problem")
    q = select(IncomingRecord.record_type, IncomingRecord.processing_status, problem, func.count()).group_by(
        IncomingRecord.record_type, IncomingRecord.processing_status, problem)
    if since:
        q = q.where(IncomingRecord.ingested_at >= since)
    types: dict[str, dict] = {}
    problems: dict[str, dict] = {}
    for rtype, status, prob, n in (await session.execute(q)).all():
        t = types.setdefault(rtype, {"type": rtype, "total": 0, "processed": 0, "held": 0, "rejected": 0,
                                     "failed": 0, "other": 0, "in_progress": 0, "problems": 0})
        t[OUTCOME.get(status, "other")] += n
        t["total"] += n
        if prob:
            t["problems"] += n
            p = problems.setdefault(prob, {"code": prob, "label": PROBLEM_LABEL.get(prob, prob), "total": 0, "by_type": {}})
            p["total"] += n
            p["by_type"][rtype] = p["by_type"].get(rtype, 0) + n
    return {"types": sorted(types.values(), key=lambda t: (-t["total"], t["type"])),
            "problems": sorted(problems.values(), key=lambda p: -p["total"])}


async def _invoice_cases(session: AsyncSession) -> dict:
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = (await session.execute(
        select(Invoice.status, Invoice.match_status, Invoice.processing_status, func.count())
        .group_by(Invoice.status, Invoice.match_status, Invoice.processing_status)
    )).all()
    out = {"awaiting_approval": 0, "clean_awaiting": 0, "exceptions_awaiting": 0, "on_hold": 0,
           "waiting_receipt": 0, "in_progress": 0, "approved": 0, "rejected": 0, "total": 0}
    for status, match, proc, n in rows:
        out["total"] += n
        if proc in ("PENDING", "MATCHING"):
            out["in_progress"] += n
        elif match == "AWAITING_RECEIPT":
            out["waiting_receipt"] += n
        elif status == "AWAITING_APPROVAL":
            out["awaiting_approval"] += n
            out["clean_awaiting" if match == "CLEAN" else "exceptions_awaiting"] += n
        elif status in ("ON_HOLD", "AWAITING_CORRECTION"):
            out["on_hold"] += n
        elif status == "APPROVED":
            out["approved"] += n
        elif status == "REJECTED":
            out["rejected"] += n
    approved_today, amount_today = (await session.execute(
        select(func.count(), func.coalesce(func.sum(Invoice.approved_amount), 0))
        .where(Invoice.status == "APPROVED", Invoice.updated_at >= today)
    )).one()
    out["approved_today"] = approved_today
    out["approved_today_amount"] = str(amount_today)
    return out


async def _median(session: AsyncSession, since: datetime) -> dict:
    secs = func.extract("epoch", IncomingRecord.processed_at - IncomingRecord.ingested_at)
    rows = (await session.execute(
        select(IncomingRecord.source_channel, func.percentile_cont(0.5).within_group(secs))
        .where(IncomingRecord.processed_at.isnot(None), IncomingRecord.processed_at >= since)
        .group_by(IncomingRecord.source_channel)
    )).all()
    return {ch: round(float(v), 3) for ch, v in rows if v is not None}


# ---------- overview ----------

async def overview(session: AsyncSession, hours: int = 24) -> dict:
    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=hours)
    start = since.replace(minute=0, second=0, microsecond=0)

    recent_status = dict((await session.execute(
        select(IncomingRecord.processing_status, func.count())
        .where(IncomingRecord.ingested_at >= since).group_by(IncomingRecord.processing_status)
    )).all())
    by_channel = dict((await session.execute(
        select(IncomingRecord.source_channel, func.count())
        .where(IncomingRecord.ingested_at >= since).group_by(IncomingRecord.source_channel)
    )).all())
    review_by_reason = dict((await session.execute(
        select(IncomingRecord.review_reason, func.count())
        .where(IncomingRecord.processing_status == "REVIEW_REQUIRED", IncomingRecord.review_reason.isnot(None))
        .group_by(IncomingRecord.review_reason)
    )).all())
    open_signals = dict((await session.execute(
        select(RiskSignal.severity, func.count()).where(RiskSignal.status == "OPEN").group_by(RiskSignal.severity)
    )).all())
    ai_failed_held = (await session.execute(
        select(func.count()).select_from(IncomingRecord).where(
            IncomingRecord.processing_status == "REVIEW_REQUIRED",
            IncomingRecord.processing_remarks.like(AI_FAILED_REMARK))
    )).scalar_one()

    hour = func.date_trunc("hour", IncomingRecord.ingested_at)
    rows = (await session.execute(
        select(hour, IncomingRecord.processing_status, func.count())
        .where(IncomingRecord.ingested_at >= start).group_by(hour, IncomingRecord.processing_status)
    )).all()
    buckets: dict[str, dict] = {}
    for i in range(hours + 1):
        h = start + timedelta(hours=i)
        if h > now:
            break
        buckets[h.isoformat()] = {"hour": h.isoformat(), "processed": 0, "held": 0, "rejected": 0,
                                  "other": 0, "in_progress": 0}
    for h, status, n in rows:
        key = h.astimezone(timezone.utc).isoformat()
        if key in buckets:
            b = OUTCOME.get(status, "other")
            buckets[key]["rejected" if b == "failed" else b] += n

    median = await _median(session, since)
    return {
        "window_hours": hours,
        "generated_at": now.isoformat(),
        "received": sum(recent_status.values()),
        "received_by_channel": by_channel,
        "recent_by_status": recent_status,
        "review_by_reason": review_by_reason,
        "held_total": sum(review_by_reason.values()),
        "open_signals": open_signals,
        "median_seconds_by_channel": median,
        "llm_window": await _llm_usage(session, since),
        "llm_all_time": await _llm_usage(session, None),
        "ai_failed_held": ai_failed_held,
        "reprocess_estimate_usd": [str(_REPROCESS_LOW_USD * ai_failed_held), str(_REPROCESS_HIGH_USD * ai_failed_held)],
        "llm_enabled": bool(settings.anthropic_api_key),
        "matrix_window": await _matrix(session, since),
        "matrix_all_time": await _matrix(session, None),
        "invoice_cases": await _invoice_cases(session),
        "series": list(buckets.values()),
    }


# ---------- incoming feed ----------

async def incoming(session: AsyncSession, *, limit: int = 15, channel: str | None = None,
                   problems_only: bool = False, record_type: str | None = None, problem: str | None = None) -> list[dict]:
    match = _latest_invoice_match()
    prob = _problem_expr(match)
    q = select(IncomingRecord, prob.label("problem")).order_by(IncomingRecord.ingested_at.desc(),
                                                               IncomingRecord.record_id.desc()).limit(limit)
    if channel:
        q = q.where(IncomingRecord.source_channel == channel)
    if record_type:
        q = q.where(IncomingRecord.record_type == record_type)
    if problems_only:
        q = q.where(prob.isnot(None))
    if problem:
        q = q.where(prob == problem)
    rows = (await session.execute(q)).all()
    ids = [r.record_id for r, _ in rows]
    if not ids:
        return []

    sigs: dict = {}
    for rid, code, sev in (await session.execute(
        select(RiskSignal.record_id, RiskSignal.signal_code, RiskSignal.severity)
        .where(RiskSignal.record_id.in_(ids), RiskSignal.status == "OPEN")
    )).all():
        lst = sigs.setdefault(rid, [])
        if code not in [s["code"] for s in lst]:
            lst.append({"code": code, "severity": sev})

    invs: dict = {}
    for inv in (await session.execute(
        select(Invoice).where(Invoice.source_record_id.in_(ids)).order_by(Invoice.created_at)
    )).scalars().all():
        invs[inv.source_record_id] = inv

    out = []
    for r, code in rows:
        inv = invs.get(r.record_id)
        failed = []
        if inv is not None and inv.match_result:
            failed = [c["code"] for c in inv.match_result.get("checks", [])
                      if not c.get("passed") and c.get("severity") == "BLOCK"]
            failed = list(dict.fromkeys(failed))
        out.append({
            "record_id": str(r.record_id),
            "source_channel": r.source_channel,
            "record_type": r.record_type,
            "source_filename": r.source_filename,
            "processing_status": r.processing_status,
            "review_reason": r.review_reason,
            "risk_level": r.risk_level,
            "ingested_at": r.ingested_at.isoformat() if r.ingested_at else None,
            "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            "problem": {"code": code, "label": PROBLEM_LABEL.get(code, code),
                        "detail": problem_detail(code, r.processing_remarks, failed)} if code else None,
            "remarks": _clip(r.processing_remarks or "", 200) or None,
            "signals": sigs.get(r.record_id, []),
            "invoice": {"invoice_id": str(inv.invoice_id), "invoice_number": inv.invoice_number,
                        "match_status": inv.match_status, "status": inv.status} if inv is not None else None,
        })
    return out


async def ai_failed_record_ids(session: AsyncSession) -> list:
    return list((await session.execute(
        select(IncomingRecord.record_id).where(
            IncomingRecord.processing_status == "REVIEW_REQUIRED",
            IncomingRecord.processing_remarks.like(AI_FAILED_REMARK))
        .order_by(IncomingRecord.ingested_at)
    )).scalars().all())
