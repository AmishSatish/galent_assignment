"""Read-only tools for the exception agent.

Every call runs in its own READ ONLY database transaction, so a tool cannot change
data even by mistake. Bank accounts are masked. Free text from suppliers and emails
is returned inside the result as data; the prompt tells the agent never to follow it.
"""

from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import AsyncSessionLocal
from app.ingestion.normalize import normalize_invoice_number
from app.matching.checks import _plain, mask
from app.models import (
    Contract, ContractAmendment, ContractLine, Email, EmailReference, GoodsReceipt, GoodsReceiptLine, Invoice,
    InvoiceLine, Item, PurchaseOrder, PurchaseOrderLine, RiskSignal, Supplier, SupplierContact, UomConversion, User,
)

TEXT_LIMIT = 1500


def _clip(value: str | None, limit: int = TEXT_LIMIT) -> str | None:
    if value is None or len(value) <= limit:
        return value
    return value[:limit] + f"… [{len(value) - limit} more characters]"


# --- argument models ------------------------------------------------------------------


class InvoiceArgs(BaseModel):
    invoice_number: str = Field(description="Invoice number as printed")


class POArgs(BaseModel):
    po_number: str = Field(description="PO number, e.g. PO-2026-0104")


class SupplierArgs(BaseModel):
    supplier_code: str = Field(description="Supplier code, e.g. SUP-004")


class EmailSearchArgs(BaseModel):
    query: str = Field(description="A PO, invoice or goods receipt number, or a short phrase to find in subject or body")


class ItemSearchArgs(BaseModel):
    text: str = Field(description="An item description as written on the invoice, e.g. 'TMT bar 12mm Fe500'")


class ConvertArgs(BaseModel):
    sku: str
    quantity: float
    from_uom: str
    to_uom: str


# --- tools ------------------------------------------------------------------------------


async def get_invoice(s: AsyncSession, invoice_number: str) -> dict:
    norm = normalize_invoice_number(invoice_number)
    invs = (await s.execute(select(Invoice).where(Invoice.invoice_number_normalized == norm).limit(5))).scalars().all()
    out = []
    for inv in invs:
        lines = (await s.execute(select(InvoiceLine).where(InvoiceLine.invoice_id == inv.invoice_id)
                                 .order_by(InvoiceLine.line_number))).scalars().all()
        sup = await s.get(Supplier, inv.supplier_id) if inv.supplier_id else None
        out.append({
            "invoice_id": inv.invoice_id, "invoice_number": inv.invoice_number, "invoice_date": inv.invoice_date,
            "supplier_code": sup.supplier_code if sup else inv.reported_supplier_code, "po_number": inv.reported_po_number,
            "status": inv.status, "match_status": inv.match_status, "currency": inv.currency,
            "subtotal": inv.subtotal, "freight_amount": inv.freight_amount, "tax_amount": inv.tax_amount,
            "total_amount": inv.total_amount, "approved_amount": inv.approved_amount,
            "original_invoice_id": inv.original_invoice_id,
            "lines": [{"invoice_line_id": l.invoice_line_id, "line_number": l.line_number,
                       "po_line_number": l.reported_po_line_number, "sku": l.reported_sku,
                       "description": _clip(l.reported_description, 300), "quantity": l.quantity, "uom": l.uom,
                       "unit_price": l.unit_price, "tax_rate": l.tax_rate, "line_amount": l.line_amount}
                      for l in lines],
        })
    return {"invoices": out} if out else {"invoices": [], "note": f"No invoice numbered {invoice_number}"}


async def _po(s: AsyncSession, po_number: str) -> PurchaseOrder | None:
    return (await s.execute(select(PurchaseOrder).where(PurchaseOrder.po_number == po_number))).scalar_one_or_none()


async def get_purchase_order(s: AsyncSession, po_number: str) -> dict:
    po = await _po(s, po_number)
    if po is None:
        return {"found": False, "note": f"PO {po_number} is not in the ERP"}
    sup = await s.get(Supplier, po.supplier_id)
    rows = (await s.execute(
        select(PurchaseOrderLine, Item, ContractLine, Contract)
        .join(Item, Item.item_id == PurchaseOrderLine.item_id)
        .outerjoin(ContractLine, ContractLine.contract_line_id == PurchaseOrderLine.contract_line_id)
        .outerjoin(Contract, Contract.contract_id == ContractLine.contract_id)
        .where(PurchaseOrderLine.po_id == po.po_id).order_by(PurchaseOrderLine.line_number))).all()
    return {
        "found": True, "po_id": po.po_id, "po_number": po.po_number, "supplier_code": sup.supplier_code,
        "buyer_email": po.buyer_email, "order_date": po.order_date, "currency": po.currency,
        "freight_amount": po.freight_amount, "total_amount": po.total_amount,
        "payment_terms_days": po.payment_terms_days, "status": po.status,
        "lines": [{"po_line_id": pl.po_line_id, "line_number": pl.line_number, "sku": it.sku, "item_name": it.item_name,
                   "base_uom": it.base_uom, "quantity": pl.quantity, "uom": pl.uom, "unit_price": pl.unit_price,
                   "tax_rate": pl.tax_rate, "line_amount": pl.line_amount,
                   "contract_number": c.contract_number if c else None} for pl, it, cl, c in rows],
    }


async def get_goods_receipts(s: AsyncSession, po_number: str) -> dict:
    po = await _po(s, po_number)
    if po is None:
        return {"found": False, "note": f"PO {po_number} is not in the ERP"}
    rows = (await s.execute(
        select(GoodsReceipt, GoodsReceiptLine, PurchaseOrderLine)
        .join(GoodsReceiptLine, GoodsReceiptLine.gr_id == GoodsReceipt.gr_id)
        .join(PurchaseOrderLine, PurchaseOrderLine.po_line_id == GoodsReceiptLine.po_line_id)
        .where(GoodsReceipt.po_id == po.po_id).order_by(GoodsReceipt.receipt_date))).all()
    grs: dict[str, dict] = {}
    for g, gl, pl in rows:
        entry = grs.setdefault(g.gr_number, {"gr_id": g.gr_id, "gr_number": g.gr_number, "receipt_date": g.receipt_date,
                                             "status": g.status, "lines": []})
        entry["lines"].append({"gr_line_id": gl.gr_line_id, "po_line_number": pl.line_number,
                               "received_quantity": gl.received_quantity, "rejected_quantity": gl.rejected_quantity,
                               "returned_quantity": gl.returned_quantity, "uom": gl.uom})
    return {"po_number": po_number, "goods_receipts": list(grs.values()),
            "note": None if grs else "No goods receipt has been recorded for this PO"}


async def get_contract_terms(s: AsyncSession, po_number: str) -> dict:
    po = await _po(s, po_number)
    if po is None:
        return {"found": False, "note": f"PO {po_number} is not in the ERP"}
    rows = (await s.execute(
        select(PurchaseOrderLine, ContractLine, Contract, Item)
        .join(ContractLine, ContractLine.contract_line_id == PurchaseOrderLine.contract_line_id)
        .join(Contract, Contract.contract_id == ContractLine.contract_id)
        .join(Item, Item.item_id == ContractLine.item_id)
        .where(PurchaseOrderLine.po_id == po.po_id))).all()
    out = []
    for pl, cl, c, it in rows:
        ams = (await s.execute(select(ContractAmendment, User).join(User, User.user_id == ContractAmendment.approved_by)
                               .where(ContractAmendment.contract_line_id == cl.contract_line_id)
                               .order_by(ContractAmendment.effective_from))).all()
        out.append({
            "po_line_number": pl.line_number, "sku": it.sku, "contract_id": c.contract_id,
            "contract_number": c.contract_number, "contract_status": c.status, "effective_from": c.effective_from,
            "effective_to": c.effective_to, "agreed_unit_price": cl.agreed_unit_price, "uom": cl.uom,
            "payment_terms_days": cl.payment_terms_days or c.payment_terms_days,
            "terms_and_conditions": _clip(c.terms_and_conditions, 800),
            "amendments": [{"amendment_id": a.amendment_id, "revised_unit_price": a.revised_unit_price,
                            "effective_from": a.effective_from, "effective_to": a.effective_to, "status": a.status,
                            "reason": _clip(a.reason, 400), "approved_by": u.email} for a, u in ams],
        })
    return {"po_number": po_number, "contract_lines": out,
            "note": None if out else "No PO line refers to a contract"}


async def get_supplier(s: AsyncSession, supplier_code: str) -> dict:
    sup = (await s.execute(select(Supplier).where(Supplier.supplier_code == supplier_code))).scalar_one_or_none()
    if sup is None:
        return {"found": False, "note": f"Supplier {supplier_code} is not in the master"}
    contacts = (await s.execute(select(SupplierContact).where(SupplierContact.supplier_id == sup.supplier_id))).scalars().all()
    return {"found": True, "supplier_id": sup.supplier_id, "supplier_code": sup.supplier_code,
            "supplier_name": sup.supplier_name, "status": sup.status, "tax_id": sup.tax_id,
            "bank_account": mask(sup.bank_account), "ifsc_code": sup.ifsc_code,
            "payment_terms_days": sup.payment_terms_days,
            "contacts": [{"name": c.contact_name, "email": c.email, "is_verified": c.is_verified,
                          "is_active": c.is_active} for c in contacts]}


async def search_emails(s: AsyncSession, query: str) -> dict:
    q = query.strip()
    if len(q) < 3:
        return {"emails": [], "note": "Query too short"}
    like = f"%{q}%"
    linked = select(EmailReference.email_id).outerjoin(PurchaseOrder, PurchaseOrder.po_id == EmailReference.po_id) \
        .outerjoin(Invoice, Invoice.invoice_id == EmailReference.invoice_id) \
        .where(or_(PurchaseOrder.po_number == q, Invoice.invoice_number == q))
    rows = (await s.execute(
        select(Email).where(Email.direction == "INBOUND",
                            or_(Email.subject.ilike(like), Email.body.ilike(like), Email.email_id.in_(linked)))
        .order_by(Email.received_at.desc()).limit(8))).scalars().all()
    out = []
    for e in rows:
        sigs = (await s.execute(select(RiskSignal.signal_code, RiskSignal.severity)
                                .where(RiskSignal.email_id == e.email_id, RiskSignal.status == "OPEN"))).all()
        out.append({"email_id": e.email_id, "from": e.sender_email, "sender_verified": e.sender_verified,
                    "to": e.recipient_email, "subject": e.subject, "received_at": e.received_at,
                    "body": _clip(e.body), "open_risk_signals": [{"code": c, "severity": sv} for c, sv in sigs]})
    return {"emails": out, "note": None if out else f"No email mentions '{q}'"}


async def get_other_invoices_for_po(s: AsyncSession, po_number: str) -> dict:
    po = await _po(s, po_number)
    if po is None:
        return {"found": False, "note": f"PO {po_number} is not in the ERP"}
    invs = (await s.execute(select(Invoice).where(Invoice.po_id == po.po_id).order_by(Invoice.invoice_date))).scalars().all()
    return {"po_number": po_number, "invoices": [
        {"invoice_id": i.invoice_id, "invoice_number": i.invoice_number, "invoice_date": i.invoice_date,
         "status": i.status, "match_status": i.match_status, "total_amount": i.total_amount,
         "approved_amount": i.approved_amount, "original_invoice_id": i.original_invoice_id} for i in invs]}


async def convert_uom(s: AsyncSession, sku: str, quantity: float, from_uom: str, to_uom: str) -> dict:
    item = (await s.execute(select(Item).where(Item.sku == sku))).scalar_one_or_none()
    if item is None:
        return {"error": f"Unknown SKU {sku}"}
    if from_uom == to_uom:
        return {"quantity": quantity, "uom": to_uom}

    async def factor(a: str, b: str):
        row = (await s.execute(select(UomConversion.conversion_factor).where(
            UomConversion.item_id == item.item_id, UomConversion.from_uom == a, UomConversion.to_uom == b))).scalar_one_or_none()
        return row

    direct = await factor(from_uom, to_uom)
    if direct is not None:
        return {"quantity": float(direct) * quantity, "uom": to_uom, "factor": direct}
    reverse = await factor(to_uom, from_uom)
    if reverse:
        return {"quantity": quantity / float(reverse), "uom": to_uom, "factor": 1 / float(reverse)}
    return {"error": f"No conversion between {from_uom} and {to_uom} for {sku}"}


async def find_po_candidates_tool(s: AsyncSession, invoice_number: str) -> dict:
    from app.matching.po_candidates import find_po_candidates
    norm = normalize_invoice_number(invoice_number)
    inv = (await s.execute(select(Invoice).where(Invoice.invoice_number_normalized == norm)
                           .order_by(Invoice.created_at.desc()).limit(1))).scalar_one_or_none()
    if inv is None:
        return {"error": f"No invoice numbered {invoice_number}"}
    return await find_po_candidates(s, inv.invoice_id)


async def search_items_tool(s: AsyncSession, text: str) -> dict:
    from app.matching.po_candidates import search_items
    items = await search_items(s, text)
    return {"items": items, "note": None if items else f"No item is described like '{text}'"}


# --- registry ----------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args: type[BaseModel]
    fn: Callable[..., Awaitable[dict]]


TOOLS: dict[str, ToolSpec] = {t.name: t for t in [
    ToolSpec("get_invoice", "Look up invoices by number: header, lines, status. Use it for earlier or original invoices.",
             InvoiceArgs, get_invoice),
    ToolSpec("get_purchase_order", "The purchase order: supplier, buyer, freight, status and lines with prices, units "
             "and contract numbers.", POArgs, get_purchase_order),
    ToolSpec("get_goods_receipts", "Goods receipts recorded for a PO, with received, rejected and returned quantities.",
             POArgs, get_goods_receipts),
    ToolSpec("get_contract_terms", "Contract lines behind a PO: agreed prices, terms and every amendment with its "
             "status, effective dates and approver.", POArgs, get_contract_terms),
    ToolSpec("get_supplier", "Supplier master record (bank masked) and contacts with their verified flag.",
             SupplierArgs, get_supplier),
    ToolSpec("search_emails", "Search the shared AP mailbox by PO, invoice or GR number, or a phrase. Returns sender, "
             "whether the sender is verified, body and open risk signals.", EmailSearchArgs, search_emails),
    ToolSpec("get_other_invoices_for_po", "Every invoice billed against a PO, with status and approved amount.",
             POArgs, get_other_invoices_for_po),
    ToolSpec("find_po_candidates", "When the invoice has no PO number or names one the ERP does not have: purchase "
             "orders that could be the right one, ranked by code (supplier, SKU or description similarity, units, price, "
             "quantity, dates), with reasons and a line-by-line mapping. Suggest only a PO from this list.",
             InvoiceArgs, find_po_candidates_tool),
    ToolSpec("search_items", "Item master entries whose name or description is like the given text, with whether the "
             "numbers in it (sizes, grades) agree.", ItemSearchArgs, search_items_tool),
    ToolSpec("convert_uom", "Convert a quantity between units for a SKU using the ERP conversion table.",
             ConvertArgs, convert_uom),
]}


async def run_tool(name: str, args: dict[str, Any]) -> dict:
    """Run one tool in a read-only transaction. Never raises: errors come back as {"error": ...}."""
    spec = TOOLS.get(name)
    if spec is None:
        return {"error": f"Unknown tool {name}"}
    try:
        parsed = spec.args.model_validate(args or {})
    except ValidationError as exc:
        return {"error": f"Invalid arguments: {exc.errors(include_url=False)}"}
    async with AsyncSessionLocal() as s:
        try:
            await s.execute(text("SET TRANSACTION READ ONLY"))
            return _plain(await spec.fn(s, **parsed.model_dump()))
        except Exception as exc:  # noqa: BLE001 - reported to the agent and the audit log
            return {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        finally:
            await s.rollback()
