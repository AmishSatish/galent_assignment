"""Reviewer actions on invoice cases, and the case views the screens use.

Approve is the only action that changes money: it re-runs every check inside the
transaction (with the PO row locked, so two approvals cannot use the same received
quantity), refuses if anything changed since the proposal was made, then commits
the received quantities and the invoice status. Every action needs a name and a note,
and writes an invoice_actions row plus an audit row with the values before and after.
"""

import json
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.validate import _recipient
from app.config import settings
from app.matching.checks import _plain, run_checks
from app.matching.loader import load_snapshot
from app.models import (
    AgentDecision, Approval, Email, EmailReference, GoodsReceipt, GoodsReceiptLine, IncomingRecord, Invoice, InvoiceAction,
    InvoiceException, InvoiceLine, InvoiceReceiptAllocation, PurchaseOrder, Supplier,
)
from app.repositories import audit
from app.repositories.domain import snapshot as row_snapshot

OPEN_STATUSES = ("AWAITING_APPROVAL", "ON_HOLD", "AWAITING_CORRECTION")
FINAL_STATUSES = ("APPROVED", "REJECTED", "SUPERSEDED", "PAYMENT_RELEASED")
AP_MAILBOX = f"ap@{settings.internal_email_domain}"


class StaleProposal(ValueError):
    """The facts behind a proposal changed; the invoice was queued for a fresh match."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _state(inv: Invoice) -> dict:
    return {"status": inv.status, "processing_status": inv.processing_status, "approved_amount": inv.approved_amount,
            "hold_reason": inv.hold_reason, "routed_to": inv.routed_to, "version": inv.version}


async def _invoice(s: AsyncSession, invoice_id) -> Invoice:
    inv = await s.get(Invoice, invoice_id, with_for_update=True)
    if inv is None:
        raise LookupError("invoice not found")
    return inv


async def _pending_decision(s: AsyncSession, inv: Invoice, decision_id=None) -> AgentDecision:
    q = select(AgentDecision).where(AgentDecision.invoice_id == inv.invoice_id, AgentDecision.status == "PENDING")
    if decision_id:
        q = q.where(AgentDecision.decision_id == decision_id)
    d = (await s.execute(q.order_by(AgentDecision.created_at.desc()).limit(1).with_for_update())).scalar_one_or_none()
    if d is None:
        raise ValueError("There is no open proposal for this invoice (it may have been decided or replaced).")
    return d


def _log(s, inv: Invoice, action: str, reviewer: str, note: str, *, decision=None, details=None, before=None,
         audit_action: str | None = None) -> None:
    s.add(InvoiceAction(invoice_id=inv.invoice_id, decision_id=decision.decision_id if decision else None,
                        action=action, actor_name=reviewer, note=note, details=_plain(details or {})))
    audit.add(s, action=audit_action or f"REVIEWER_{action}", actor_type=audit.HUMAN, actor_id=reviewer,
              record_id=inv.source_record_id, invoice_id=inv.invoice_id, trace_id=inv.trace_id,
              details=_plain({"note": note, "decision_id": decision.decision_id if decision else None, **(details or {})}),
              before=_plain(before) if before else None, after=_plain(_state(inv)))


# --- approve -----------------------------------------------------------------------------


async def approve(s: AsyncSession, invoice_id, *, decision_id, payload_hash: str, reviewer: str, note: str) -> Invoice:
    inv = await _invoice(s, invoice_id)
    dec = await _pending_decision(s, inv, decision_id)
    if not (dec.validation or {}).get("approvable"):
        raise ValueError("This proposal cannot be approved as it stands (it failed code checks or asks for a person). "
                         "Use Reject, Hold, Route, Send email or Ask the agent again.")
    if payload_hash != dec.payload_hash:
        raise ValueError("The proposal on your screen is not the current one. Reload and review it again.")
    if inv.po_id:  # one approval at a time per PO: received quantities cannot be used twice
        await s.execute(select(PurchaseOrder.po_id).where(PurchaseOrder.po_id == inv.po_id).with_for_update())

    snap = await load_snapshot(s, inv.invoice_id)
    result = run_checks(snap)
    if result.fingerprint != dec.match_fingerprint:
        before = _state(inv)
        dec.status = "SUPERSEDED"
        inv.processing_status = "PENDING"
        _log(s, inv, "APPROVE", reviewer, note, decision=dec, before=before, audit_action="APPROVAL_REFUSED_STALE",
             details={"reason": "facts changed since the proposal", "versions_then": dec.record_versions,
                      "versions_now": snap.versions})
        await s.commit()
        raise StaleProposal("The invoice, PO, goods receipts, contract or rules changed since this proposal was made. "
                            "It has been sent for a fresh match; review the new proposal.")

    before = _state(inv)
    approval = Approval(decision_id=dec.decision_id, approver_name=reviewer, decision="APPROVED", comments=note,
                        approved_payload_hash=payload_hash,
                        verification_details=_plain({"fingerprint": result.fingerprint, "record_versions": snap.versions}))
    s.add(approval)
    await s.flush()

    action = dec.recommended_action
    changes = dec.proposed_changes or {}
    effect: dict = {}
    if action in ("APPROVE_FULL", "APPROVE_PARTIAL"):
        effect["allocations"] = await _allocate(s, snap, changes.get("allocations") or [], approval.approval_id)
        inv.status, inv.approved_amount = "APPROVED", dec.proposed_payable_amount
        inv.hold_reason = inv.routed_to = None
        if snap.original is not None:
            orig = await s.get(Invoice, snap.original.invoice_id, with_for_update=True)
            if orig is not None and orig.status not in ("APPROVED", "PAYMENT_RELEASED", "SUPERSEDED"):
                ob = _state(orig)
                orig.status, orig.processing_status = "SUPERSEDED", "DONE"
                orig.version += 1
                await s.execute(AgentDecision.__table__.update().where(
                    AgentDecision.invoice_id == orig.invoice_id, AgentDecision.status == "PENDING").values(status="SUPERSEDED"))
                audit.add(s, action="INVOICE_SUPERSEDED", actor_type=audit.HUMAN, actor_id=reviewer,
                          record_id=orig.source_record_id, invoice_id=orig.invoice_id, trace_id=orig.trace_id,
                          details={"by_invoice": inv.invoice_number, "note": note}, before=_plain(ob), after=_plain(_state(orig)))
                effect["superseded"] = orig.invoice_number
    elif action == "REQUEST_CREDIT_NOTE":
        inv.status, inv.hold_reason = "AWAITING_CORRECTION", f"Credit note or corrected invoice requested ({reviewer})"
    elif action == "REJECT_DUPLICATE":
        inv.status, inv.hold_reason = "REJECTED", f"Rejected as a duplicate by {reviewer}: {note}"
    elif action == "HOLD_FOR_RECEIPT":
        inv.status, inv.processing_status = "ON_HOLD", "WAITING"
        inv.hold_reason = f"Waiting for goods receipt (approved by {reviewer}). Matched again when it arrives."
    elif action in ("ROUTE_BUYER", "ROUTE_SUPPLIER_MASTER"):
        inv.status, inv.routed_to = "ON_HOLD", action.removeprefix("ROUTE_")
        inv.hold_reason = f"Routed to {inv.routed_to.replace('_', ' ').lower()} by {reviewer}: {note}"
    else:
        raise ValueError(f"{action} cannot be approved.")
    if inv.processing_status not in ("WAITING",):
        inv.processing_status = "DONE"
    inv.version += 1
    dec.status = "APPROVED"
    new_status = "ESCALATED" if action.startswith("ROUTE_") else "RESOLVED"
    for e in (await s.execute(select(InvoiceException).where(InvoiceException.invoice_id == inv.invoice_id,
                                                             InvoiceException.status == "OPEN"))).scalars():
        e.status = new_status
        if new_status == "RESOLVED":
            e.resolved_at = _now()
    if inv.source_record_id:  # what is left open (low, advisory) is settled by this decision
        from app.repositories.review import _close_signals
        effect["signals_closed"] = await _close_signals(s, inv.source_record_id, None, reviewer, note)
    _log(s, inv, "APPROVE", reviewer, note, decision=dec, before=before, audit_action="PROPOSAL_APPROVED",
         details={"approval_id": approval.approval_id, "action": action, "amount": dec.proposed_payable_amount,
                  "payload_hash": payload_hash, **effect})
    return inv


async def _allocate(s: AsyncSession, snap, plan: list[dict], approval_id) -> list[dict]:
    """Commit received quantities to this invoice, oldest goods receipt first (base units)."""
    if not plan:
        return []
    po_line_ids = {uuid.UUID(p["po_line_id"]) for p in plan}
    used = dict((await s.execute(
        select(InvoiceReceiptAllocation.gr_line_id, func.sum(InvoiceReceiptAllocation.allocated_base_quantity))
        .where(InvoiceReceiptAllocation.status == "COMMITTED").group_by(InvoiceReceiptAllocation.gr_line_id))).all())
    rows = (await s.execute(
        select(GoodsReceiptLine, GoodsReceipt).join(GoodsReceipt, GoodsReceipt.gr_id == GoodsReceiptLine.gr_id)
        .where(GoodsReceiptLine.po_line_id.in_(po_line_ids), GoodsReceipt.status == "POSTED")
        .order_by(GoodsReceipt.receipt_date, GoodsReceipt.gr_number))).all()
    out = []
    for p in plan:
        pl = snap.po.lines[uuid.UUID(p["po_line_id"])]
        need = Decimal(p["base_quantity"])
        for gl, g in rows:
            if need <= 0:
                break
            if gl.po_line_id != pl.po_line_id:
                continue
            factor = Decimal(1) if gl.uom == pl.base_uom else snap.factors.get((pl.item_id, gl.uom))
            if factor is None:
                continue
            free = (gl.received_quantity - gl.rejected_quantity - gl.returned_quantity) * factor - used.get(gl.gr_line_id, Decimal(0))
            take = min(free, need)
            if take <= 0:
                continue
            s.add(InvoiceReceiptAllocation(invoice_line_id=uuid.UUID(p["invoice_line_id"]), gr_line_id=gl.gr_line_id,
                                           allocated_base_quantity=take, status="COMMITTED", approval_id=approval_id))
            used[gl.gr_line_id] = used.get(gl.gr_line_id, Decimal(0)) + take
            need -= take
            out.append({"line_number": p["line_number"], "gr_number": g.gr_number, "base_quantity": take,
                        "base_uom": pl.base_uom})
        if need > 0:
            raise ValueError(f"Line {p['line_number']}: only part of the quantity could be matched to goods receipts. "
                             "Nothing was approved.")
    return out


# --- other actions -------------------------------------------------------------------------


async def reject(s: AsyncSession, invoice_id, *, decision_id, reviewer: str, note: str) -> Invoice:
    inv = await _invoice(s, invoice_id)
    dec = await _pending_decision(s, inv, decision_id)
    before = _state(inv)
    s.add(Approval(decision_id=dec.decision_id, approver_name=reviewer, decision="REJECTED", comments=note,
                   approved_payload_hash=dec.payload_hash or ""))
    dec.status = "REJECTED"
    # Rejecting is final for the invoice: it leaves the queue. A person can reopen it from Processed.
    inv.status, inv.processing_status = "REJECTED", "DONE"
    inv.hold_reason = f"Rejected by {reviewer}: {note}"
    inv.version += 1
    _log(s, inv, "REJECT", reviewer, note, decision=dec, before=before, audit_action="PROPOSAL_REJECTED",
         details={"action": dec.recommended_action})
    return inv


async def send_email(s: AsyncSession, invoice_id, *, to: str, subject: str, body: str, reviewer: str, note: str) -> Invoice:
    inv = await _invoice(s, invoice_id)
    snap = await load_snapshot(s, inv.invoice_id)
    recipient = await _recipient(s, to, snap)
    if recipient is None:
        raise ValueError(f"No {to.lower().replace('_', ' ')} contact on file for this invoice; nothing was sent.")
    dec = (await s.execute(select(AgentDecision).where(AgentDecision.invoice_id == inv.invoice_id)
                           .order_by(AgentDecision.created_at.desc()).limit(1))).scalar_one_or_none()
    em = Email(message_id=f"<ap-{uuid.uuid4()}@{settings.internal_email_domain}>", thread_id=inv.invoice_number,
               sender_email=AP_MAILBOX, recipient_email=recipient["email"], subject=subject[:500], body=body,
               received_at=_now(), sender_verified=True, processing_status="SENT", direction="OUTBOUND",
               invoice_id=inv.invoice_id, decision_id=dec.decision_id if dec else None, sent_by=reviewer)
    s.add(em)
    await s.flush()
    _log(s, inv, "SEND_EMAIL", reviewer, note, decision=dec, audit_action="EMAIL_SENT",
         details={"email_id": em.email_id, "to": recipient, "subject": subject,
                  "delivery": "recorded only (demo: nothing leaves the machine)"})
    return inv


async def route(s: AsyncSession, invoice_id, *, to: str, reviewer: str, note: str) -> Invoice:
    inv = await _invoice(s, invoice_id)
    before = _state(inv)
    inv.status, inv.routed_to = "ON_HOLD", to
    inv.hold_reason = f"Routed to {to.replace('_', ' ').lower()} by {reviewer}: {note}"
    inv.version += 1
    _log(s, inv, "ROUTE", reviewer, note, before=before, details={"to": to})
    return inv


async def hold(s: AsyncSession, invoice_id, *, reviewer: str, note: str) -> Invoice:
    inv = await _invoice(s, invoice_id)
    before = _state(inv)
    inv.status, inv.processing_status = "ON_HOLD", "WAITING"
    inv.hold_reason = f"On hold ({reviewer}): {note}. Matched again when a PO, goods receipt or email for it arrives."
    inv.version += 1
    _log(s, inv, "HOLD", reviewer, note, before=before)
    return inv


async def ask_again(s: AsyncSession, invoice_id, *, reviewer: str, note: str) -> Invoice:
    inv = await _invoice(s, invoice_id)
    if inv.processing_status in ("PENDING", "MATCHING", "AGENT_RUNNING"):
        raise ValueError("This invoice is already being processed.")
    if inv.status in ("APPROVED", "PAYMENT_RELEASED", "REJECTED", "SUPERSEDED"):
        raise ValueError(f"The invoice is {inv.status.lower().replace('_', ' ')}; it cannot be re-examined.")
    before = _state(inv)
    inv.agent_note = note
    inv.processing_status = "PENDING"
    _log(s, inv, "ASK_AGENT_AGAIN", reviewer, note, before=before,
         details={"agent_enabled": settings.agent_enabled})
    return inv


async def reopen(s: AsyncSession, invoice_id, *, reviewer: str, note: str) -> Invoice:
    """A rejected invoice goes back to the queue: code matches it again from scratch and makes a new proposal.
    Approved invoices are never reopened: that would undo a decision about money."""
    inv = await _invoice(s, invoice_id)
    if inv.status != "REJECTED":
        raise ValueError("Only a rejected invoice can be reopened"
                         + (": an approval is final (a credit note or a corrected invoice fixes it)." if inv.status in
                            ("APPROVED", "PAYMENT_RELEASED") else f" (this one is {inv.status.lower().replace('_', ' ')})."))
    if inv.original_invoice_id is None:
        newer = (await s.execute(select(Invoice.invoice_id).where(Invoice.original_invoice_id == inv.invoice_id).limit(1))
                 ).scalar_one_or_none()
        if newer:
            raise ValueError("A corrected invoice has replaced this one; reopen that one instead.")
    before = _state(inv)
    inv.status, inv.processing_status, inv.hold_reason, inv.routed_to = "AWAITING_APPROVAL", "PENDING", None, None
    inv.version += 1
    _log(s, inv, "REOPEN", reviewer, note, before=before, audit_action="INVOICE_REOPENED")
    return inv


async def link_po(s: AsyncSession, invoice_id, *, po_number: str, reviewer: str, note: str) -> Invoice:
    """A person says which PO this invoice is for. The invoice is matched again against it.

    Invoice lines are mapped to PO lines the way the candidate search paired them (the mapping the
    person saw); lines it could not pair stay unmapped and fail the line checks as before.
    """
    inv = await _invoice(s, invoice_id)
    if inv.status not in OPEN_STATUSES:
        raise ValueError(f"The invoice is {inv.status.lower().replace('_', ' ')}; its PO cannot be changed.")
    if inv.processing_status in ("PENDING", "MATCHING", "AGENT_RUNNING"):
        raise ValueError("This invoice is being processed; try again in a moment.")
    po = (await s.execute(select(PurchaseOrder).where(func.upper(PurchaseOrder.po_number) == po_number.strip().upper()))
          ).scalar_one_or_none()
    if po is None:
        raise ValueError(f"PO {po_number} is not in the ERP.")
    if po.status not in ("OPEN", "PARTIALLY_RECEIVED", "FULLY_RECEIVED"):
        raise ValueError(f"PO {po.po_number} is {po.status.lower()}; it cannot be billed.")
    if inv.supplier_id and po.supplier_id != inv.supplier_id:
        raise ValueError(f"PO {po.po_number} belongs to another supplier.")
    if inv.po_id == po.po_id:
        raise ValueError(f"The invoice is already linked to {po.po_number}.")
    before = {**_state(inv), "po_id": inv.po_id}
    link = await apply_po(s, inv, po)
    inv.status, inv.processing_status, inv.hold_reason, inv.routed_to = "AWAITING_APPROVAL", "PENDING", None, None
    inv.version += 1
    _log(s, inv, "LINK_PO", reviewer, note, before=before, audit_action="INVOICE_PO_LINKED", details=link)
    return inv


async def apply_po(s: AsyncSession, inv: Invoice, po: PurchaseOrder) -> dict:
    """Point the invoice at `po`, mapping its lines the way the candidate search paired them.

    Lines it could not pair stay unmapped (the matcher still tries their SKU) and fail the line
    checks as before. Returns what was done, for the audit entry.
    """
    from app.matching.po_candidates import find_po_candidates
    cands = await find_po_candidates(s, inv.invoice_id, limit=50)
    cand = next((c for c in cands["candidates"] if c["po_id"] == str(po.po_id)), None)
    lines = (await s.execute(select(InvoiceLine).where(InvoiceLine.invoice_id == inv.invoice_id))).scalars().all()
    mapping = {m["invoice_line"]: m for m in (cand["lines"] if cand else []) if m.get("score", 0) > 0 and m.get("po_line_id")}
    mapped = []
    for l in lines:
        m = mapping.get(l.line_number)
        l.po_line_id = uuid.UUID(m["po_line_id"]) if m else None
        if m:
            mapped.append({"invoice_line": l.line_number, "po_line_number": m["po_line_number"], "how": m["how"]})
    inv.po_id = po.po_id
    return {"po_number": po.po_number, "reported_po_number": inv.reported_po_number,
            "candidate_score": cand["score"] if cand else None, "from_candidates": cand is not None,
            "lines_mapped": mapped, "lines_unmapped": sorted(l.line_number for l in lines if l.line_number not in mapping)}


async def link_arrived_po(s: AsyncSession, po_id) -> int:
    """A PO just arrived. Invoices that named it before it existed are linked to it (no guess: the
    number printed on the invoice is the PO's number, and the supplier agrees) and matched again."""
    po = await s.get(PurchaseOrder, po_id)
    if po is None:
        return 0
    invs = (await s.execute(select(Invoice).where(
        Invoice.po_id.is_(None), func.upper(func.trim(Invoice.reported_po_number)) == po.po_number.upper(),
        Invoice.status.in_(OPEN_STATUSES), Invoice.processing_status.in_(["DONE", "WAITING", "FAILED"]),
        (Invoice.supplier_id.is_(None)) | (Invoice.supplier_id == po.supplier_id)).with_for_update())).scalars().all()
    for inv in invs:
        before = {**_state(inv), "po_id": None}
        link = await apply_po(s, inv, po)
        inv.status, inv.processing_status, inv.hold_reason = "AWAITING_APPROVAL", "PENDING", None
        inv.version += 1
        audit.add(s, action="INVOICE_PO_LINKED", actor_type=audit.SYSTEM, actor_id="invoice-matcher",
                  record_id=inv.source_record_id, invoice_id=inv.invoice_id, trace_id=inv.trace_id,
                  details=_plain({**link, "how": "The PO named on the invoice arrived"}),
                  before=_plain(before), after=_plain(_state(inv)))
    return len(invs)


# --- views ----------------------------------------------------------------------------------


def _decision_brief(d: AgentDecision | None) -> dict | None:
    if d is None:
        return None
    rec = (d.evidence_snapshot or {}).get("recommendation") or {}
    return {"decision_id": d.decision_id, "action": d.recommended_action, "label": d.review_label,
            "decided_by": d.decided_by, "status": d.status, "amount": d.proposed_payable_amount,
            "amount_basis": d.amount_basis, "confidence": d.confidence_score,
            "summary": d.reasoning, "approvable": (d.validation or {}).get("approvable", False),
            "created_at": d.created_at, "has_email": bool(d.draft_email), "questions": rec.get("questions_for_reviewer", [])}


async def list_cases(s: AsyncSession, limit: int = 200, processed: bool = False, days: int = 30) -> list[dict]:
    """Open cases (default), or cases a person settled in the last `days` days (processed=True)."""
    latest = (select(AgentDecision.invoice_id, func.max(AgentDecision.created_at).label("at"))
              .group_by(AgentDecision.invoice_id).subquery())
    rows = (await s.execute(
        select(Invoice, Supplier, PurchaseOrder, AgentDecision)
        .outerjoin(Supplier, Supplier.supplier_id == Invoice.supplier_id)
        .outerjoin(PurchaseOrder, PurchaseOrder.po_id == Invoice.po_id)
        .outerjoin(latest, latest.c.invoice_id == Invoice.invoice_id)
        .outerjoin(AgentDecision, (AgentDecision.invoice_id == Invoice.invoice_id) & (AgentDecision.created_at == latest.c.at))
        .where(((Invoice.status.in_(FINAL_STATUSES)) & (Invoice.updated_at >= func.now() - timedelta(days=days))
                & Invoice.processing_status.notin_(["PENDING", "MATCHING", "AGENT_RUNNING"])) if processed else
               ((Invoice.status.in_(OPEN_STATUSES)) | (Invoice.processing_status.in_(["PENDING", "MATCHING", "AGENT_RUNNING"]))))
        .order_by(Invoice.updated_at.desc()).limit(limit))).all()
    last_act = {}
    if processed and rows:
        acts = (await s.execute(select(InvoiceAction).where(InvoiceAction.invoice_id.in_([r[0].invoice_id for r in rows]))
                                .order_by(InvoiceAction.created_at))).scalars().all()
        for a in acts:
            last_act[a.invoice_id] = {"action": a.action, "by": a.actor_name, "note": a.note, "at": a.created_at}
    out = []
    for inv, sup, po, dec in rows:
        res = inv.match_result or {}
        out.append({
            "invoice_id": inv.invoice_id, "record_id": inv.source_record_id, "invoice_number": inv.invoice_number,
            "invoice_date": inv.invoice_date, "supplier_code": sup.supplier_code if sup else inv.reported_supplier_code,
            "supplier_name": sup.supplier_name if sup else inv.reported_supplier_name,
            "po_number": po.po_number if po else inv.reported_po_number, "currency": inv.currency,
            "total_amount": inv.total_amount, "status": inv.status, "processing_status": inv.processing_status,
            "match_status": inv.match_status, "failed_checks": (res.get("summary") or {}).get("failed", 0),
            "failed_codes": sorted({c["code"] for c in res.get("checks", []) if not c.get("passed") and c.get("severity") == "BLOCK"}),
            "warnings": (res.get("summary") or {}).get("warnings", 0), "hold_reason": inv.hold_reason,
            "routed_to": inv.routed_to, "updated_at": inv.updated_at,
            "decision": _decision_brief(dec) if dec is not None and dec.status == "PENDING" else None,
            "last_decision": _decision_brief(dec),
            "last_action": last_act.get(inv.invoice_id),
            "can_reopen": inv.status == "REJECTED",
        })
    return _plain(out)


async def case_detail(s: AsyncSession, invoice_id) -> dict:
    inv = await s.get(Invoice, invoice_id)
    if inv is None:
        raise LookupError("invoice not found")
    sup = await s.get(Supplier, inv.supplier_id) if inv.supplier_id else None
    po = await s.get(PurchaseOrder, inv.po_id) if inv.po_id else None
    rec = await s.get(IncomingRecord, inv.source_record_id)
    lines = (await s.execute(select(InvoiceLine).where(InvoiceLine.invoice_id == invoice_id)
                             .order_by(InvoiceLine.line_number))).scalars().all()
    decisions = (await s.execute(select(AgentDecision).where(AgentDecision.invoice_id == invoice_id)
                                 .order_by(AgentDecision.created_at.desc()))).scalars().all()
    current = next((d for d in decisions if d.status == "PENDING"), None)
    exceptions = (await s.execute(select(InvoiceException).where(InvoiceException.invoice_id == invoice_id)
                                  .order_by(InvoiceException.detected_at.desc()))).scalars().all()
    actions = (await s.execute(select(InvoiceAction).where(InvoiceAction.invoice_id == invoice_id)
                               .order_by(InvoiceAction.created_at.desc()))).scalars().all()
    approvals = (await s.execute(select(Approval).join(AgentDecision, AgentDecision.decision_id == Approval.decision_id)
                                 .where(AgentDecision.invoice_id == invoice_id).order_by(Approval.decided_at.desc()))).scalars().all()
    # Every email on the case: what AP sent, and what came in linked to this invoice or its PO.
    linked = EmailReference.invoice_id == invoice_id
    if inv.po_id:
        linked = linked | (EmailReference.po_id == inv.po_id)
    ref = select(EmailReference.email_id).where(linked)
    emails = (await s.execute(select(Email).where((Email.invoice_id == invoice_id) | Email.email_id.in_(ref))
                              .order_by(Email.received_at.desc()))).scalars().all()
    snap = await load_snapshot(s, inv.invoice_id)
    recipients = {r: await _recipient(s, r, snap) for r in ("SUPPLIER", "BUYER", "SUPPLIER_MASTER")}
    allocations = (await s.execute(
        select(InvoiceReceiptAllocation, GoodsReceiptLine, GoodsReceipt)
        .join(InvoiceLine, InvoiceLine.invoice_line_id == InvoiceReceiptAllocation.invoice_line_id)
        .join(GoodsReceiptLine, GoodsReceiptLine.gr_line_id == InvoiceReceiptAllocation.gr_line_id)
        .join(GoodsReceipt, GoodsReceipt.gr_id == GoodsReceiptLine.gr_id)
        .where(InvoiceLine.invoice_id == invoice_id))).all()

    def full(d: AgentDecision) -> dict:
        ev = d.evidence_snapshot or {}
        return {**_decision_brief(d), "reasoning": d.reasoning, "proposed_changes": d.proposed_changes,
                "validation": d.validation, "recommendation": ev.get("recommendation"), "tool_log": ev.get("tool_log", []),
                "draft_email": json.loads(d.draft_email) if d.draft_email else None, "payload_hash": d.payload_hash,
                "model_name": d.model_name, "prompt_version": d.prompt_version, "cost_usd": d.cost_usd,
                "input_tokens": d.input_tokens, "output_tokens": d.output_tokens, "latency_ms": d.latency_ms,
                "tool_calls": d.tool_calls, "record_versions": d.record_versions}

    from app.repositories import pipeline_trace, signals as signals_repo
    pipeline = await pipeline_trace.for_record(s, inv.source_record_id) if inv.source_record_id else None
    sigs = (await signals_repo.list_signals(s, record_id=inv.source_record_id, limit=100))[0] if inv.source_record_id else []
    return _plain({
        "pipeline": pipeline,
        "signals": [signals_repo.to_dict(g) for g in sigs],
        "invoice": {**row_snapshot(inv, exclude={"match_result"}), "supplier_name": sup.supplier_name if sup else None,
                    "supplier_code": sup.supplier_code if sup else inv.reported_supplier_code,
                    "po_number": po.po_number if po else inv.reported_po_number,
                    "buyer_email": po.buyer_email if po else None},
        "record_id": inv.source_record_id, "trace_id": inv.trace_id or (rec.trace_id if rec else None),
        "lines": [row_snapshot(l) for l in lines],
        "match": inv.match_result,
        "exceptions": [row_snapshot(e) for e in exceptions if e.status == "OPEN"],
        "decision": full(current) if current else None,
        "last_decision": full(decisions[0]) if decisions else None,
        "decisions": [_decision_brief(d) for d in decisions],
        "actions": [row_snapshot(a) for a in actions],
        "approvals": [row_snapshot(a) for a in approvals],
        "emails": [row_snapshot(e) for e in emails],
        "recipients": recipients,
        "allocations": [{"gr_number": g.gr_number, "base_quantity": a.allocated_base_quantity, "status": a.status,
                         "created_at": a.created_at} for a, gl, g in allocations],
        "agent_enabled": settings.agent_enabled,
    })


async def counts(s: AsyncSession) -> dict:
    rows = (await s.execute(select(Invoice.status, func.count()).group_by(Invoice.status))).all()
    pending = (await s.execute(select(func.count()).select_from(AgentDecision).where(AgentDecision.status == "PENDING"))).scalar_one()
    return {"by_status": {k: v for k, v in rows}, "awaiting_decision": pending}
