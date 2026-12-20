"""Process one stored invoice: match → (agent → validate) → proposal for a person.

  CLEAN             code proposes "approve in full" (3-way match); a person approves or rejects
  AWAITING_RECEIPT  nothing received yet: invoice ON_HOLD, re-matched when a goods receipt arrives
  EXCEPTIONS        the agent investigates (if enabled); code checks its output; a person decides

Nothing here changes money or supplier data: that happens only in app.invoicing.cases
after a person approves. Every step is written to the audit log under the invoice's
intake trace, so it appears on the record's Activity timeline.
"""

import hashlib
import json
import logging
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.runner import AgentRun, investigate
from app.agent.schemas import Recommendation
from app.agent.validate import Validation, validate
from app.config import settings
from app.database import AsyncSessionLocal
from app.matching.checks import AWAITING_RECEIPT, CLEAN, EXCEPTIONS, FULL_INVOICE, MatchResult, money, run_checks
from app.matching.facts import Snapshot
from app.matching.loader import load_snapshot
from app.matching.po_candidates import find_po_candidates
from app.models import AgentDecision, IncomingRecord, Invoice, InvoiceException
from app.repositories import audit

log = logging.getLogger(__name__)
ACTOR = "invoice-matcher"

# What approving each action would do to the invoice (shown to the approver beforehand).
TARGET_STATUS = {
    "APPROVE_FULL": "APPROVED", "APPROVE_PARTIAL": "APPROVED", "REQUEST_CREDIT_NOTE": "AWAITING_CORRECTION",
    "REJECT_DUPLICATE": "REJECTED", "HOLD_FOR_RECEIPT": "ON_HOLD", "ROUTE_BUYER": "ON_HOLD",
    "ROUTE_SUPPLIER_MASTER": "ON_HOLD", "NEEDS_HUMAN": None,
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --- queue ---------------------------------------------------------------------------


async def claim_next(s: AsyncSession) -> uuid.UUID | None:
    row = (await s.execute(text("""
        UPDATE invoices SET processing_status = 'MATCHING', process_attempts = process_attempts + 1
        WHERE invoice_id = (
            SELECT invoice_id FROM invoices WHERE processing_status = 'PENDING'
            ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1)
        RETURNING invoice_id
    """))).scalar_one_or_none()
    await s.commit()
    return row


async def reset_interrupted(s: AsyncSession) -> int:
    res = await s.execute(update(Invoice).where(Invoice.processing_status.in_(["MATCHING", "AGENT_RUNNING"]))
                          .values(processing_status="PENDING"))
    await s.commit()
    return res.rowcount or 0


async def requeue_waiting(s: AsyncSession, *, po_ids: list | None = None, invoice_ids: list | None = None) -> int:
    """Invoices on hold for a document are matched again when a PO, goods receipt or email for them arrives."""
    conds = []
    if po_ids:
        conds.append(Invoice.po_id.in_(po_ids))
    if invoice_ids:
        conds.append(Invoice.invoice_id.in_(invoice_ids))
    if not conds:
        return 0
    res = await s.execute(update(Invoice).where(Invoice.processing_status == "WAITING", or_(*conds))
                          .values(processing_status="PENDING"))
    return res.rowcount or 0


# --- helpers -------------------------------------------------------------------------


def _num(v) -> Decimal | None:
    try:
        return money(Decimal(str(v))) if v is not None else None
    except (InvalidOperation, ValueError):
        return None


def payload_hash(decision_id, invoice_id, action: str, basis: str | None, amount, fingerprint: str) -> str:
    """What the approver approves. The screen sends it back; any difference refuses the approval."""
    body = {"decision_id": str(decision_id), "invoice_id": str(invoice_id), "action": action,
            "amount_basis": basis, "amount": str(amount) if amount is not None else None, "fingerprint": fingerprint}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def allocation_plan(result: MatchResult, basis: str | None) -> list[dict]:
    received_only = basis in ("RECEIVED_QUANTITY", "RECEIVED_QUANTITY_AT_AGREED_PRICE")
    plan = []
    for l in result.lines:
        if l.po_line_id is None or l.qty_base is None:
            continue
        qty = l.payable_base if received_only else l.qty_base
        if qty > 0:
            plan.append({"invoice_line_id": str(l.invoice_line_id), "line_number": l.line_number,
                         "po_line_id": str(l.po_line_id), "base_quantity": str(qty), "base_uom": l.base_uom})
    return plan


async def _store_exceptions(s: AsyncSession, inv: Invoice, snap: Snapshot, result: MatchResult) -> None:
    now = _now()
    for old in (await s.execute(select(InvoiceException).where(
            InvoiceException.invoice_id == inv.invoice_id, InvoiceException.status == "OPEN"))).scalars():
        old.status, old.resolved_at = "RESOLVED", now
    for c in result.exceptions:
        rule = snap.rules.get(c.rule_code or "")
        s.add(InvoiceException(
            invoice_id=inv.invoice_id, invoice_line_id=c.invoice_line_id, rule_id=rule["rule_id"] if rule else None,
            exception_type=c.code, check_code=c.code, message=c.message[:4000],
            expected_value={"value": json.loads(json.dumps(c.expected, default=str))},
            actual_value={"value": json.loads(json.dumps(c.actual, default=str))},
            variance_amount=_num(c.variance), status="OPEN"))


async def _supersede_pending(s: AsyncSession, invoice_id) -> int:
    res = await s.execute(update(AgentDecision).where(AgentDecision.invoice_id == invoice_id,
                                                      AgentDecision.status == "PENDING").values(status="SUPERSEDED"))
    return res.rowcount or 0


def _audit(s, inv: Invoice, record_id, action: str, *, actor_type=audit.SYSTEM, actor_id=ACTOR, **kw):
    audit.add(s, action=action, actor_type=actor_type, actor_id=actor_id, record_id=record_id,
              invoice_id=inv.invoice_id, trace_id=inv.trace_id, **kw)


async def _find_pos(s: AsyncSession, inv: Invoice) -> None:
    """No PO (or an unknown one): code ranks the POs this invoice could be for. A person links one."""
    cands = await find_po_candidates(s, inv.invoice_id)
    inv.match_result = {**inv.match_result, "po_candidates": cands}
    top = cands["candidates"][0] if cands["candidates"] else None
    _audit(s, inv, inv.source_record_id, "PO_CANDIDATES_FOUND", details={
        "reported_po_number": inv.reported_po_number, "strength": cands["strength"], "searched": cands.get("searched"),
        "candidates": [{"po_number": c["po_number"], "score": c["score"]} for c in cands["candidates"]],
        "top": top and {"po_number": top["po_number"], "score": top["score"], "reasons": top["reasons"]}})


# --- processing ------------------------------------------------------------------------


async def process_invoice(invoice_id) -> None:
    try:
        await _process(invoice_id)
    except Exception as exc:  # noqa: BLE001
        log.exception("Invoice %s failed", invoice_id)
        async with AsyncSessionLocal() as s:
            inv = await s.get(Invoice, invoice_id, with_for_update=True)
            if inv is not None:
                inv.processing_status = "FAILED"
                _audit(s, inv, inv.source_record_id, "INVOICE_PROCESSING_FAILED",
                       details={"error": f"{type(exc).__name__}: {str(exc)[:500]}"})
                await s.commit()


async def _process(invoice_id) -> None:
    # Step 1: deterministic match (one short transaction)
    async with AsyncSessionLocal() as s:
        inv = await s.get(Invoice, invoice_id, with_for_update=True)
        if inv is None:
            return
        rec = await s.get(IncomingRecord, inv.source_record_id)
        inv.trace_id = inv.trace_id or (rec.trace_id if rec else None)
        snap = await load_snapshot(s, invoice_id)
        result = run_checks(snap)
        superseded = await _supersede_pending(s, invoice_id)
        await _store_exceptions(s, inv, snap, result)
        inv.match_status, inv.match_result, inv.matched_at = result.outcome, result.to_json(), _now()
        _audit(s, inv, inv.source_record_id, "INVOICE_MATCHED", details={
            "outcome": result.outcome, "failed_checks": sorted(result.failed_codes()),
            "problems": [c.message for c in result.exceptions],
            "warnings": sorted({c.code for c in result.checks if not c.passed and c.severity == "WARN"}),
            "payable": {k: str(v) for k, v in result.payable.items()}, "fingerprint": result.fingerprint,
            "earlier_proposals_superseded": superseded, "record_versions": snap.versions})
        if "PO_FOUND" in result.failed_codes():
            await _find_pos(s, inv)   # after the match entry, so the audit log reads in order

        if result.outcome == CLEAN:
            _code_proposal(s, inv, snap, result)
            inv.status, inv.processing_status, inv.hold_reason, inv.routed_to = "AWAITING_APPROVAL", "DONE", None, None
        elif result.outcome == AWAITING_RECEIPT:
            inv.status, inv.processing_status = "ON_HOLD", "WAITING"
            inv.hold_reason = (f"Waiting for goods receipt: nothing has been received on "
                               f"{snap.po.po_number if snap.po else 'the PO'} yet. Matched again when it arrives.")
            _audit(s, inv, inv.source_record_id, "INVOICE_ON_HOLD", details={"reason": inv.hold_reason})
        else:
            inv.processing_status = "AGENT_RUNNING"
        note = inv.agent_note
        await s.commit()

    if result.outcome != EXCEPTIONS:
        return

    # Step 2: the agent (outside any transaction: it can take a while)
    run: AgentRun | None = None
    if settings.agent_enabled:
        run = await investigate(snap, result, reviewer_note=note, trace_id=inv.trace_id)

    # Step 3: code checks the agent's output and stores the proposal
    async with AsyncSessionLocal() as s:
        inv = await s.get(Invoice, invoice_id, with_for_update=True)
        if inv is None or inv.processing_status != "AGENT_RUNNING":
            return  # changed meanwhile (re-queued by a new document or a person)
        if run is not None:
            _audit(s, inv, inv.source_record_id, "AGENT_INVESTIGATED", actor_type=audit.AI_AGENT,
                   actor_id=run.model, details={**run.audit_details(), "tool_log": run.tool_log,
                                                "output": run.recommendation.model_dump(mode="json") if run.recommendation else None})
        if run is not None and run.recommendation is not None:
            v = await validate(s, run.recommendation, snap, result)
            _audit(s, inv, inv.source_record_id, "AGENT_OUTPUT_CHECKED", details=v.to_json())
            _agent_proposal(s, inv, snap, result, run, v)
        else:
            reason = ("The agent is turned off (AGENT_ENABLED=false)." if run is None
                      else f"The agent did not produce a recommendation: {run.error}")
            _fallback_proposal(s, inv, snap, result, run, reason)
        inv.status, inv.processing_status, inv.agent_note = "AWAITING_APPROVAL", "DONE", None
        await s.commit()


def _add_decision(s, inv: Invoice, snap: Snapshot, result: MatchResult, **fields) -> AgentDecision:
    did = uuid.uuid4()
    action, basis, amount = fields["recommended_action"], fields.get("amount_basis"), fields.get("proposed_payable_amount")
    target = TARGET_STATUS.get(action)
    changes = {"invoice_status": target}
    if action in ("APPROVE_FULL", "APPROVE_PARTIAL"):
        changes.update({"approved_amount": str(amount), "allocations": allocation_plan(result, basis),
                        "supersedes_invoice": snap.original.invoice_number if snap.original else None})
    if action.startswith("ROUTE_"):
        changes["routed_to"] = action.removeprefix("ROUTE_")
    d = AgentDecision(
        decision_id=did, invoice_id=inv.invoice_id, record_versions=snap.versions, match_fingerprint=result.fingerprint,
        proposed_changes=changes, trace_id=inv.trace_id, status="PENDING", requires_approval=True,
        payload_hash=payload_hash(did, inv.invoice_id, action, basis, amount, result.fingerprint), **fields)
    s.add(d)
    _audit(s, inv, inv.source_record_id, "PROPOSAL_READY", details={
        "decision_id": str(did), "decided_by": d.decided_by, "review_label": d.review_label, "action": action,
        "amount_basis": basis, "amount": str(amount) if amount is not None else None, "proposed_changes": changes})
    return d


def _code_proposal(s, inv: Invoice, snap: Snapshot, result: MatchResult) -> None:
    n = len(result.lines)
    grs = sorted({g for l in result.lines for g in l.gr_numbers})
    reasoning = (f"3-way match: the invoice agrees with PO {snap.po.po_number} and goods receipt(s) "
                 f"{', '.join(grs) or '-'} on all {n} line(s): quantities received, prices within the agreed "
                 f"price and tolerance, arithmetic, tax, freight and supplier master data. All "
                 f"{len(result.checks)} checks passed. This is strong evidence for approval; a person still approves.")
    warn = [c.message for c in result.checks if not c.passed and c.severity == "WARN"]
    if warn:
        reasoning += " Notes: " + " ".join(warn)
    _add_decision(s, inv, snap, result, recommended_action="APPROVE_FULL", amount_basis=FULL_INVOICE,
                  proposed_payable_amount=inv.total_amount, reasoning=reasoning, decided_by="CODE",
                  review_label="THREE_WAY_MATCH", confidence_score=Decimal(1), model_name="deterministic-match",
                  prompt_version=None, evidence_snapshot={"match": result.to_json()},
                  validation={"passed": True, "approvable": True, "label": "THREE_WAY_MATCH", "failures": [], "notes": []})


def _agent_proposal(s, inv: Invoice, snap: Snapshot, result: MatchResult, run: AgentRun, v: Validation) -> None:
    rec: Recommendation = run.recommendation
    _add_decision(
        s, inv, snap, result, recommended_action=rec.action, amount_basis=v.amount_basis,
        proposed_payable_amount=v.payable_amount, reasoning=rec.summary, decided_by="AGENT",
        review_label=v.label, confidence_score=Decimal(str(round(rec.confidence, 4))),
        draft_email=json.dumps(rec.draft_email.model_dump()) if rec.draft_email else None,
        model_name=run.model, prompt_version=f"{run.prompt_id}@{run.prompt_version}",
        evidence_snapshot={"recommendation": rec.model_dump(mode="json"), "tool_log": run.tool_log,
                           "match": result.to_json()},
        validation=v.to_json(), input_tokens=run.input_tokens, output_tokens=run.output_tokens,
        cost_usd=run.cost_usd, latency_ms=run.latency_ms, tool_calls=run.tool_calls)


def _fallback_proposal(s, inv: Invoice, snap: Snapshot, result: MatchResult, run: AgentRun | None, reason: str) -> None:
    failed = " ".join(c.message for c in result.exceptions)
    _add_decision(
        s, inv, snap, result, recommended_action="NEEDS_HUMAN", amount_basis=None, proposed_payable_amount=None,
        reasoning=f"{reason} A person must review the failed checks: {failed}", decided_by="CODE",
        review_label="NEEDS_PERSON", model_name=run.model if run else None,
        prompt_version=f"{run.prompt_id}@{run.prompt_version}" if run else None,
        evidence_snapshot={"match": result.to_json(), "tool_log": run.tool_log if run else []},
        validation={"passed": False, "approvable": False, "label": "NEEDS_PERSON", "failures": [reason], "notes": []},
        input_tokens=run.input_tokens if run else None, output_tokens=run.output_tokens if run else None,
        cost_usd=run.cost_usd if run else None, latency_ms=run.latency_ms if run else None,
        tool_calls=run.tool_calls if run else None)
