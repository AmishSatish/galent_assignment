"""Risk signals: advisory only. They never block, change data or trigger actions."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import IncomingRecord, RiskSignal
from app.repositories import audit

SEVERITY_RANK = {"NONE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3}


@dataclass
class SignalSpec:
    code: str
    severity: str
    explanation: str
    detector: str
    source: str = "RULE"
    evidence: dict[str, Any] = field(default_factory=dict)
    invoice_id: UUID | None = None
    email_id: UUID | None = None
    supplier_id: UUID | None = None


def add(session: AsyncSession, record_id: UUID, spec: SignalSpec, trace_id: str | None) -> RiskSignal:
    row = RiskSignal(
        record_id=record_id, invoice_id=spec.invoice_id, email_id=spec.email_id, supplier_id=spec.supplier_id,
        signal_code=spec.code, severity=spec.severity, source=spec.source, detector=spec.detector,
        evidence=spec.evidence, explanation=spec.explanation, trace_id=trace_id,
    )
    session.add(row)
    audit.add(session, action="RISK_SIGNAL_RAISED", record_id=record_id, invoice_id=spec.invoice_id,
              trace_id=trace_id, actor_type=audit.AI_AGENT if spec.source == "LLM" else audit.SYSTEM,
              details={"signal_code": spec.code, "severity": spec.severity, "source": spec.source,
                       "detector": spec.detector, "explanation": spec.explanation, "evidence": spec.evidence})
    return row


async def refresh_risk_level(session: AsyncSession, record_id: UUID) -> str:
    """incoming_records.risk_level = highest OPEN signal severity."""
    await session.flush()
    rows = (await session.execute(
        select(RiskSignal.severity).where(RiskSignal.record_id == record_id, RiskSignal.status == "OPEN")
    )).scalars().all()
    level = max(rows, key=lambda s: SEVERITY_RANK[s], default="NONE")
    record = await session.get(IncomingRecord, record_id)
    if record is not None and record.risk_level != level:
        record.risk_level = level
    return level


async def list_signals(session: AsyncSession, *, code: str | None = None, severity: str | None = None,
                       status: str | None = None, record_id: UUID | None = None, limit: int = 100,
                       offset: int = 0) -> tuple[list[RiskSignal], int]:
    q = select(RiskSignal)
    if code:
        q = q.where(RiskSignal.signal_code == code)
    if severity:
        q = q.where(RiskSignal.severity == severity)
    if status:
        q = q.where(RiskSignal.status == status)
    if record_id:
        q = q.where(RiskSignal.record_id == record_id)
    total = (await session.execute(select(func.count()).select_from(q.subquery()))).scalar_one()
    rank = case({"HIGH": 0, "MEDIUM": 1, "LOW": 2}, value=RiskSignal.severity, else_=3)
    rows = (await session.execute(
        q.order_by(rank, RiskSignal.created_at).limit(limit).offset(offset)
    )).scalars().all()
    return list(rows), total


async def review(session: AsyncSession, signal_id: UUID, *, action: str, reviewer: str, note: str) -> RiskSignal:
    signal = await session.get(RiskSignal, signal_id, with_for_update=True)
    if signal is None:
        raise LookupError("signal not found")
    if signal.status != "OPEN":
        raise ValueError(f"signal is already {signal.status}")
    before = {"status": signal.status}
    signal.status = "ACKNOWLEDGED" if action == "ACKNOWLEDGE" else "DISMISSED"
    signal.reviewed_by = reviewer
    signal.review_note = note
    signal.reviewed_at = datetime.now(timezone.utc)
    audit.add(session, action=f"RISK_SIGNAL_{signal.status}", actor_type=audit.HUMAN, actor_id=reviewer,
              record_id=signal.record_id, invoice_id=signal.invoice_id, trace_id=signal.trace_id,
              details={"signal_id": str(signal.signal_id), "signal_code": signal.signal_code, "note": note},
              before=before, after={"status": signal.status})
    await refresh_risk_level(session, signal.record_id)
    return signal


def to_dict(s: RiskSignal) -> dict:
    return {
        "signal_id": str(s.signal_id), "record_id": str(s.record_id),
        "invoice_id": str(s.invoice_id) if s.invoice_id else None,
        "email_id": str(s.email_id) if s.email_id else None,
        "supplier_id": str(s.supplier_id) if s.supplier_id else None,
        "signal_code": s.signal_code, "severity": s.severity, "source": s.source, "detector": s.detector,
        "evidence": s.evidence, "explanation": s.explanation, "status": s.status,
        "reviewed_by": s.reviewed_by, "review_note": s.review_note,
        "reviewed_at": s.reviewed_at.isoformat() if s.reviewed_at else None,
        "created_at": s.created_at.isoformat() if s.created_at else None,
    }
