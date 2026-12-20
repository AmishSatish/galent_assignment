"""Audit trail writer. One row per pipeline step or human action; kept seven years."""

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import AuditLog

AI_AGENT, HUMAN, SYSTEM = "AI_AGENT", "HUMAN", "SYSTEM"
PIPELINE_ACTOR = "ingestion-pipeline"


def retain_until(now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    years = settings.audit_retention_years
    try:
        return now.replace(year=now.year + years)
    except ValueError:  # 29 February
        return now.replace(year=now.year + years, day=28)


def add(
    session: AsyncSession, *, action: str, actor_type: str = SYSTEM, actor_id: str = PIPELINE_ACTOR,
    record_id: UUID | None = None, invoice_id: UUID | None = None, details: dict[str, Any] | None = None,
    before: dict | None = None, after: dict | None = None, trace_id: str | None = None,
    idempotency_key: str | None = None,
) -> AuditLog:
    # Timestamp set here (not by NOW()) so steps inside one transaction keep their order.
    now = datetime.now(timezone.utc)
    row = AuditLog(
        record_id=record_id, invoice_id=invoice_id, actor_type=actor_type, actor_id=actor_id[:100],
        action=action, details=details or {}, before_value=before, after_value=after, trace_id=trace_id,
        idempotency_key=idempotency_key, created_at=now, retain_until=retain_until(now),
    )
    session.add(row)
    return row
