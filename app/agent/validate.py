"""Code checks on the agent's recommendation, before a person sees it.

Nothing the agent says is taken on trust:
  - the action must be one code allows for the failed checks
  - the amount is computed by code from the basis the agent picked, and capped
  - every cited record must exist, and every quote must appear in it
  - a freight approval must be an email from the PO's buyer naming the PO and the amount
  - email recipients come from contacts on file, never from a document
A failure does not stop the case: it goes to the person marked "needs a person",
with the reasons shown, and cannot be approved as proposed.
"""

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.policy import allowed_actions
from app.agent.schemas import APPROVING, Recommendation
from app.config import settings
from app.matching.checks import (
    AGREED_PRICE, ARITH_TOLERANCE, FULL_INVOICE, RECEIVED_QUANTITY, RECEIVED_QUANTITY_AT_AGREED_PRICE, MatchResult, money,
)
from app.matching.facts import Snapshot
from app.models import (
    Contract, ContractAmendment, Email, EmailReference, GoodsReceipt, GoodsReceiptLine, Invoice, InvoiceLine,
    PurchaseOrder, PurchaseOrderLine, RiskSignal, Supplier, SupplierContact, User,
)
from app.repositories.domain import snapshot as row_snapshot

SOURCES = {
    "invoice": [Invoice], "invoice_line": [InvoiceLine], "purchase_order": [PurchaseOrder],
    "po_line": [PurchaseOrderLine], "goods_receipt": [GoodsReceipt, GoodsReceiptLine],
    "contract_amendment": [ContractAmendment], "contract": [Contract], "email": [Email],
    "supplier": [Supplier], "risk_signal": [RiskSignal],
}

# Document identifiers (PO-2026-0104, GRN-2026-0210, DF/INV/2026/0412) and dates are not amounts.
_IDENT = re.compile(r"\b[A-Z]{2,}[A-Z0-9]*(?:[-/][A-Z0-9]+)+\b", re.I)
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b")
_AMOUNT = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?![\w])")


def amounts_in(text: str) -> list[Decimal]:
    cleaned = _DATE.sub(" ", _IDENT.sub(" ", text or ""))
    out = []
    for m in _AMOUNT.finditer(cleaned):
        try:
            out.append(Decimal(m.group(1).replace(",", "")))
        except Exception:  # noqa: BLE001
            continue
    return out


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().casefold()


@dataclass
class Validation:
    passed: bool = True
    approvable: bool = False
    label: str = "NEEDS_PERSON"
    failures: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    allowed_actions: list[str] = field(default_factory=list)
    amount_basis: str | None = None
    payable_amount: Decimal | None = None
    freight_approval: dict | None = None
    email_recipient: dict | None = None
    checked_evidence: list[dict] = field(default_factory=list)

    def fail(self, msg: str) -> None:
        self.passed = False
        self.failures.append(msg)

    def to_json(self) -> dict:
        return {
            "passed": self.passed, "approvable": self.approvable, "label": self.label, "failures": self.failures,
            "notes": self.notes, "allowed_actions": self.allowed_actions, "amount_basis": self.amount_basis,
            "payable_amount": str(self.payable_amount) if self.payable_amount is not None else None,
            "freight_approval": self.freight_approval, "email_recipient": self.email_recipient,
            "checked_evidence": self.checked_evidence,
        }


async def _find(s: AsyncSession, source: str, raw_id: str):
    try:
        key = UUID(str(raw_id))
    except ValueError:
        return None
    for model in SOURCES.get(source, []):
        row = await s.get(model, key)
        if row is not None:
            return row
    return None


async def _check_freight_email(s: AsyncSession, raw_id: str, snap: Snapshot, uncovered: Decimal) -> tuple[bool, str]:
    po = snap.po
    if po is None:
        return False, "there is no PO to approve freight against"
    em = await _find(s, "email", raw_id)
    if em is None:
        return False, f"email {raw_id} does not exist"
    if em.direction != "INBOUND":
        return False, "the cited email is an outbound message"
    if em.sender_email.lower() != po.buyer_email.lower():
        return False, f"it is from {em.sender_email}, not the PO's buyer {po.buyer_email}"
    body = f"{em.subject or ''}\n{em.body or ''}"
    linked = (await s.execute(select(EmailReference).where(EmailReference.email_id == em.email_id,
                                                           EmailReference.po_id == po.po_id))).first()
    if po.po_number.lower() not in body.lower() and linked is None:
        return False, f"it does not mention {po.po_number}"
    freight = snap.invoice.freight_amount
    if not any(a >= freight for a in amounts_in(body)):
        return False, f"it does not state an amount of at least {freight}"
    return True, f"email from the buyer {po.buyer_email} approves freight of at least {freight} for {po.po_number}"


async def _recipient(s: AsyncSession, to: str, snap: Snapshot) -> dict | None:
    if to == "SUPPLIER" and snap.supplier is not None:
        c = (await s.execute(select(SupplierContact).where(
            SupplierContact.supplier_id == snap.supplier.supplier_id, SupplierContact.is_verified.is_(True),
            SupplierContact.is_active.is_(True)).order_by(SupplierContact.contact_name).limit(1))).scalar_one_or_none()
        return {"role": to, "name": c.contact_name, "email": c.email, "source": "verified supplier contact"} if c else None
    if to == "BUYER" and snap.po is not None:
        u = (await s.execute(select(User).where(User.email == snap.po.buyer_email))).scalar_one_or_none()
        return {"role": to, "name": u.name if u else None, "email": snap.po.buyer_email, "source": "PO buyer"}
    if to == "SUPPLIER_MASTER":
        u = (await s.execute(select(User).where(User.role == "SUPPLIER_MASTER", User.is_active.is_(True))
                             .order_by(User.name).limit(1))).scalar_one_or_none()
        return {"role": to, "name": u.name, "email": u.email, "source": "supplier master team"} if u else None
    return None


async def validate(s: AsyncSession, rec: Recommendation, snap: Snapshot, result: MatchResult) -> Validation:
    v = Validation(allowed_actions=allowed_actions(result))

    # 1. action allowed for these exceptions
    if rec.action not in v.allowed_actions:
        v.fail(f"{rec.action} is not allowed for these exceptions (allowed: {', '.join(v.allowed_actions)}).")

    # 2. evidence exists and quotes are real
    if rec.action != "NEEDS_HUMAN" and not rec.evidence:
        v.fail("No evidence cited.")
    for ev in rec.evidence:
        row = await _find(s, ev.source, ev.id)
        item = {"source": ev.source, "id": ev.id, "exists": row is not None, "quote_found": None}
        if row is None:
            v.fail(f"Cited {ev.source} {ev.id} does not exist.")
        elif ev.quote:
            hay = _norm(json.dumps(row_snapshot(row), ensure_ascii=False, default=str))
            if isinstance(row, Email):
                hay += " " + _norm(f"{row.subject or ''} {row.body or ''}")
            item["quote_found"] = _norm(ev.quote[:300]) in hay
            if not item["quote_found"]:
                v.fail(f"Quote not found in {ev.source} {ev.id}: \"{ev.quote[:80]}\".")
        v.checked_evidence.append(item)

    # 3. freight approval
    extra_freight = Decimal(0)
    uncovered = Decimal(str(result.freight.get("uncovered", 0)))
    if rec.freight_approval_email_id:
        ok, why = await _check_freight_email(s, rec.freight_approval_email_id, snap, uncovered)
        v.freight_approval = {"email_id": rec.freight_approval_email_id, "valid": ok, "reason": why}
        if ok:
            extra_freight = uncovered
            v.notes.append(f"Freight approval verified: {why}.")
        else:
            v.fail(f"Freight approval not accepted: {why}.")

    # 4. amount: code computes it from the chosen basis
    options = {k: (val if k == FULL_INVOICE else money(val + extra_freight)) for k, val in result.payable.items()}
    cap = money(result.max_payable + extra_freight)
    if rec.action in APPROVING:
        if rec.action == "APPROVE_FULL" and rec.amount_basis != FULL_INVOICE:
            v.fail("APPROVE_FULL must use the FULL_INVOICE basis.")
        if rec.action == "APPROVE_PARTIAL" and rec.amount_basis in (FULL_INVOICE, "NONE"):
            v.fail("APPROVE_PARTIAL must use one of the reduced payable options.")
        failed_now = result.failed_codes()
        if failed_now & {"QUANTITY_RECEIVED", "QUANTITY_WITHIN_PO"} and rec.amount_basis not in (
                RECEIVED_QUANTITY, RECEIVED_QUANTITY_AT_AGREED_PRICE):
            v.fail("A quantity check failed, so only a received-quantity basis can be paid.")
        if "PRICE_TOLERANCE" in failed_now and rec.amount_basis not in (AGREED_PRICE, RECEIVED_QUANTITY_AT_AGREED_PRICE):
            v.fail("The price is above tolerance, so only an agreed-price basis can be paid.")
        amount = options.get(rec.amount_basis)
        if amount is not None:
            v.amount_basis, v.payable_amount = rec.amount_basis, amount
            if amount > cap + ARITH_TOLERANCE:
                v.fail(f"Amount {amount} ({rec.amount_basis}) is above what code allows ({cap}).")
            if amount <= 0:
                v.fail("The proposed amount is zero.")
    elif rec.amount_basis != "NONE":
        v.notes.append(f"Amount basis {rec.amount_basis} ignored: {rec.action} does not pay anything.")

    # 5. PO suggestion (only a suggestion; a person confirms it)
    if rec.suggested_po_number:
        po = (await s.execute(select(PurchaseOrder).where(PurchaseOrder.po_number == rec.suggested_po_number))
              ).scalar_one_or_none()
        if po is None:
            v.fail(f"Suggested PO {rec.suggested_po_number} does not exist.")
        elif snap.supplier is not None and po.supplier_id != snap.supplier.supplier_id:
            v.fail(f"Suggested PO {rec.suggested_po_number} belongs to another supplier.")
        else:
            from app.models import Invoice
            from app.matching.po_candidates import find_po_candidates
            inv = await s.get(Invoice, snap.invoice.invoice_id)
            listed = {c["po_number"] for c in ((inv.match_result or {}).get("po_candidates") or {}).get("candidates", [])} if inv else set()
            if snap.po is None and not listed:
                listed = {c["po_number"] for c in (await find_po_candidates(s, snap.invoice.invoice_id))["candidates"]}
            if snap.po is None and rec.suggested_po_number not in listed:
                v.fail(f"Suggested PO {rec.suggested_po_number} is not among the candidates code found "
                       f"({', '.join(sorted(listed)) or 'none'}).")
            else:
                v.notes.append(f"Suggested PO {rec.suggested_po_number} (a suggestion: {rec.suggestion_basis or 'no basis given'}).")

    # 6. email recipient from contacts on file
    if rec.draft_email:
        v.email_recipient = await _recipient(s, rec.draft_email.to, snap)
        if v.email_recipient is None:
            v.notes.append(f"No {rec.draft_email.to.lower().replace('_', ' ')} contact on file: the draft cannot be sent.")

    # 7. explanations refer to real failed checks
    failed = result.failed_codes()
    stray = sorted({e.check_code for e in rec.exception_explanations} - failed)
    if stray:
        v.notes.append(f"Explanations mention checks that did not fail: {', '.join(stray)}.")
    missing = sorted(failed - {e.check_code for e in rec.exception_explanations})
    if missing:
        v.notes.append(f"Not explained by the agent: {', '.join(missing)}.")

    v.approvable = v.passed and rec.action != "NEEDS_HUMAN"
    if not v.passed or rec.action == "NEEDS_HUMAN":
        v.label = "NEEDS_PERSON"
    elif rec.confidence < settings.agent_min_confidence:
        v.label = "NEEDS_PERSON"
        v.notes.append(f"Low confidence ({rec.confidence:.2f} < {settings.agent_min_confidence}).")
    else:
        v.label = "RECOMMENDED"
    return v
