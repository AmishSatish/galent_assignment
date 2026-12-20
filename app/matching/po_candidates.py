"""Which purchase order is this invoice for? Used when the invoice has no PO number, or names a PO
that is not in the ERP.

Code ranks candidates; nobody links automatically. A person (or the agent, as a suggestion that code
checks) picks one, and the three-way match runs again against it.

1. Supplier: the one already resolved for the invoice, else by code, tax ID, or a similar name (trigram).
2. POs: that supplier's open POs, plus any PO whose number looks like the one on the invoice (typos).
3. Lines: each invoice line is paired with its best PO line: exact SKU first, else trigram word
   similarity (how much of the invoice's wording appears in the item's name and description). Numbers in the text must agree:
   "TMT rod 12 mm" never matches a 16 mm rod, however similar the words.
4. Fit: unit convertible, unit price near the PO's, quantity within what is left on the PO after
   invoices already approved, PO dated on or before the invoice, same currency.

`rank()` is pure (tested on hand-built rows); `find_po_candidates()` loads the rows.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

OPEN_PO = ("OPEN", "PARTIALLY_RECEIVED", "FULLY_RECEIVED", "APPROVED", "ISSUED")
MIN_TEXT_SIMILARITY = 0.30        # word similarity below this: the description is not a match at all
STRONG = Decimal("0.80")          # score of a strong candidate
CLEAR_GAP = Decimal("0.15")       # ...that is also this far ahead of the next one

_NUM = re.compile(r"\d+(?:[.,]\d+)?")


def numbers(text: str | None) -> set[str]:
    """Numbers in a description, normalised ("12", "12.0" and "12,0" are the same)."""
    out = set()
    for m in _NUM.findall(text or ""):
        v = m.replace(",", ".")
        out.add(v.rstrip("0").rstrip(".") if "." in v else v.lstrip("0") or "0")
    return out


def _po_key(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", s.upper().replace("O", "0"))


def po_number_similarity(a: str | None, b: str | None) -> float:
    """1 minus the edit distance (a swap of two neighbours counts as one edit) over the longer length.
    "PO-2026-0140" vs "PO-2026-0104" is 0.9; "P0 2026 0104" vs "PO-2026-0104" is 1."""
    x, y = _po_key(a or ""), _po_key(b or "")
    if not x or not y:
        return 0.0
    d = [[0] * (len(y) + 1) for _ in range(len(x) + 1)]
    for i in range(len(x) + 1):
        d[i][0] = i
    for j in range(len(y) + 1):
        d[0][j] = j
    for i in range(1, len(x) + 1):
        for j in range(1, len(y) + 1):
            cost = 0 if x[i - 1] == y[j - 1] else 1
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and x[i - 1] == y[j - 2] and x[i - 2] == y[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return max(0.0, 1 - d[len(x)][len(y)] / max(len(x), len(y)))


def numbers_agree(invoice_text: str | None, item_text: str | None) -> bool:
    """Every number on the invoice line must appear in the item text (sizes, grades, dimensions)."""
    inv = numbers(invoice_text)
    return not inv or inv <= numbers(item_text)


@dataclass
class InvLine:
    line_number: int
    sku: str | None
    description: str | None
    quantity: Decimal
    uom: str
    unit_price: Decimal


@dataclass
class POLineRow:
    po_line_id: UUID
    line_number: int
    item_id: UUID
    sku: str
    item_text: str
    quantity: Decimal
    uom: str
    unit_price: Decimal
    invoiced_base: Decimal = Decimal(0)   # already approved on other invoices (base units)
    # trigram word similarity of each invoice line's description to this line's item text, by invoice line number
    similarity: dict[int, float] = field(default_factory=dict)


@dataclass
class PORow:
    po_id: UUID
    po_number: str
    supplier_id: UUID
    supplier_code: str
    status: str
    order_date: date
    currency: str
    total_amount: Decimal
    number_similarity: float = 0.0    # to the PO number written on the invoice
    lines: list[POLineRow] = field(default_factory=list)


def _to_base(qty: Decimal, uom: str, item_id: UUID, base: dict[UUID, str], factors: dict) -> Decimal | None:
    if uom == base.get(item_id):
        return qty
    f = factors.get((item_id, uom))
    return qty * f if f else None


def _line_score(il: InvLine, pl: POLineRow, base: dict[UUID, str], factors: dict) -> tuple[Decimal, dict]:
    """0..1 for how well invoice line `il` fits PO line `pl`, with the reasons."""
    why: dict[str, Any] = {"po_line_id": str(pl.po_line_id), "po_line_number": pl.line_number, "sku": pl.sku,
                           "item": pl.item_text[:120]}
    if il.sku and il.sku.strip().upper() == pl.sku.upper():
        ident, why["how"] = Decimal("1"), "SKU"
    else:
        sim = pl.similarity.get(il.line_number, 0.0)
        if sim < MIN_TEXT_SIMILARITY:
            return Decimal("0"), {**why, "how": "no match", "similarity": round(sim, 2)}
        if not numbers_agree(il.description, pl.item_text):
            return Decimal("0"), {**why, "how": "numbers differ", "similarity": round(sim, 2),
                                  "invoice_numbers": sorted(numbers(il.description)),
                                  "item_numbers": sorted(numbers(pl.item_text))}
        # 0.35 word similarity ("TMT bar 12mm" ~ "TMT rod 12 mm Fe500D ...") reads as ~0.7; sizes that agree add 0.1
        sized = bool(numbers(il.description))
        ident = Decimal(str(min(1.0, 0.45 + 0.75 * sim + (0.1 if sized else 0.0))))
        why.update(how="description", similarity=round(sim, 2), sizes_agree=sized or None)
        if il.sku:
            why["sku_on_invoice"] = il.sku
    # quantity and price, compared in base units
    inv_base = _to_base(il.quantity, il.uom, pl.item_id, base, factors)
    po_base = _to_base(pl.quantity, pl.uom, pl.item_id, base, factors)
    fit = Decimal("1")
    if inv_base is None or po_base is None:
        why["uom"] = f"{il.uom} cannot be converted to {pl.uom}"
        fit -= Decimal("0.3")
    else:
        left = po_base - pl.invoiced_base
        why["qty_fits"] = inv_base <= left
        if pl.invoiced_base:
            why["qty_left"] = float(left)
        if left <= 0:
            fit -= Decimal("0.5")          # already billed in full: very unlikely to be this PO
        elif not why["qty_fits"]:
            fit -= Decimal("0.2")
        if inv_base and po_base:
            inv_unit = il.unit_price * il.quantity / inv_base
            po_unit = pl.unit_price * pl.quantity / po_base
            diff = abs(inv_unit - po_unit) / po_unit if po_unit else Decimal("1")
            why["price_diff_pct"] = float(round(diff * 100, 1))
            if diff > Decimal("0.10"):
                fit -= Decimal("0.3")
            elif diff > Decimal("0.02"):
                fit -= Decimal("0.1")
    return max(Decimal("0"), ident * fit), why


def rank(inv_lines: list[InvLine], *, invoice_date: date, currency: str, total: Decimal, supplier_id: UUID | None,
         reported_po: str | None, pos: list[PORow], base: dict[UUID, str], factors: dict, limit: int = 5) -> dict:
    """Score every candidate PO. Returns {"candidates": [...best first], "strength": STRONG|POSSIBLE|NONE}."""
    out = []
    for po in pos:
        used: set[UUID] = set()
        lines, scores = [], []
        for il in inv_lines:
            best, best_why, best_id = Decimal("0"), None, None
            for pl in po.lines:
                if pl.po_line_id in used:
                    continue
                sc, why = _line_score(il, pl, base, factors)
                if sc > best or best_why is None:
                    best, best_why, best_id = sc, why, pl.po_line_id
            if best > 0 and best_id:
                used.add(best_id)
            scores.append(best)
            lines.append({"invoice_line": il.line_number, "invoice_text": il.sku or il.description,
                          "score": float(round(best, 2)), **(best_why or {"how": "PO has no lines"})})
        line_score = sum(scores) / len(scores) if scores else Decimal("0")
        reasons, adj = [], Decimal("0")
        matched = sum(1 for x in scores if x > 0)
        reasons.append(f"{matched} of {len(inv_lines)} line(s) match")
        if supplier_id is not None and po.supplier_id != supplier_id:
            adj -= Decimal("0.5")
            reasons.append("PO is for a different supplier")
        if po.currency != currency:
            adj -= Decimal("0.2")
            reasons.append(f"PO is in {po.currency}")
        if po.order_date > invoice_date:
            adj -= Decimal("0.2")
            reasons.append("PO is dated after the invoice")
        if reported_po and po.number_similarity >= 0.8:
            adj += Decimal(str(round((po.number_similarity - 0.6) * 0.5, 3)))   # 0.9 -> +0.15, exact -> +0.2
            reasons.append(f"PO number is close to {reported_po!r} on the invoice ({po.number_similarity:.2f})")
        if po.total_amount and total:
            gap = abs(po.total_amount - total) / po.total_amount
            if gap <= Decimal("0.02"):
                reasons.append("invoice total is within 2% of the PO total")
        if po.status not in OPEN_PO:
            adj -= Decimal("0.3")
            reasons.append(f"PO status is {po.status}")
        raw = max(Decimal("0"), line_score + adj)       # ranked uncapped, so bonuses still break ties at the top
        score = min(Decimal("1"), raw)
        out.append({"po_id": str(po.po_id), "po_number": po.po_number, "supplier_code": po.supplier_code,
                    "status": po.status, "order_date": po.order_date.isoformat(), "currency": po.currency,
                    "total_amount": str(po.total_amount), "score": float(round(score, 2)),
                    "reasons": reasons, "lines": lines, "_raw": raw})
    out = [c for c in out if c["_raw"] > 0]
    out.sort(key=lambda c: (-c["_raw"], c["po_number"]))
    out = out[:limit]
    strength = "NONE"
    if out:
        top, nxt = out[0]["_raw"], (out[1]["_raw"] if len(out) > 1 else Decimal("0"))
        strength = "STRONG" if top >= STRONG and top - nxt >= CLEAR_GAP else "POSSIBLE"
    for c in out:
        c.pop("_raw")
    return {"candidates": out, "strength": strength}


# --- loading -----------------------------------------------------------------------------------

async def _resolve_supplier(s: AsyncSession, inv) -> tuple[UUID | None, str | None]:
    from app.models import Supplier
    if inv.supplier_id:
        return inv.supplier_id, "the supplier matched at intake"
    if inv.reported_supplier_code:
        sid = (await s.execute(select(Supplier.supplier_id).where(Supplier.supplier_code == inv.reported_supplier_code))).scalar_one_or_none()
        if sid:
            return sid, "supplier code"
    if inv.reported_tax_id:
        sid = (await s.execute(select(Supplier.supplier_id).where(Supplier.tax_id == inv.reported_tax_id))).scalar_one_or_none()
        if sid:
            return sid, "tax ID"
    if inv.reported_supplier_name:
        row = (await s.execute(
            select(Supplier.supplier_id, func.similarity(Supplier.supplier_name, inv.reported_supplier_name).label("sim"))
            .where(func.similarity(Supplier.supplier_name, inv.reported_supplier_name) >= 0.45)
            .order_by(func.similarity(Supplier.supplier_name, inv.reported_supplier_name).desc()).limit(1))).first()
        if row:
            return row.supplier_id, f"a similar name (similarity {row.sim:.2f})"
    return None, None


async def find_po_candidates(s: AsyncSession, invoice_id, limit: int = 5) -> dict:
    from app.models import (
        GoodsReceiptLine, Invoice, InvoiceLine, InvoiceReceiptAllocation, Item, PurchaseOrder, PurchaseOrderLine,
        Supplier, UomConversion,
    )
    inv = await s.get(Invoice, invoice_id)
    lines = (await s.execute(select(InvoiceLine).where(InvoiceLine.invoice_id == invoice_id)
                             .order_by(InvoiceLine.line_number))).scalars().all()
    supplier_id, supplier_basis = await _resolve_supplier(s, inv)

    if not supplier_id and not inv.reported_po_number:
        return {"candidates": [], "strength": "NONE", "supplier_basis": None,
                "searched": "No supplier could be identified and the invoice has no PO number to compare."}
    found: dict = {}
    if supplier_id:
        for po, code in (await s.execute(select(PurchaseOrder, Supplier.supplier_code)
                                         .join(Supplier, Supplier.supplier_id == PurchaseOrder.supplier_id)
                                         .where(PurchaseOrder.supplier_id == supplier_id)
                                         .order_by(PurchaseOrder.order_date.desc()).limit(100))).all():
            found[po.po_id] = (po, code)
    if inv.reported_po_number:
        # trigram index narrows the field; edit distance (in Python) then decides how close each number is
        for po, code in (await s.execute(select(PurchaseOrder, Supplier.supplier_code)
                                         .join(Supplier, Supplier.supplier_id == PurchaseOrder.supplier_id)
                                         .order_by(func.similarity(PurchaseOrder.po_number, inv.reported_po_number).desc())
                                         .limit(25))).all():
            if po_number_similarity(po.po_number, inv.reported_po_number) >= 0.8:
                found[po.po_id] = (po, code)
    pos = {po.po_id: PORow(po.po_id, po.po_number, po.supplier_id, code, po.status, po.order_date, po.currency,
                           po.total_amount, po_number_similarity(po.po_number, inv.reported_po_number))
           for po, code in found.values()}
    if not pos:
        return {"candidates": [], "strength": "NONE", "supplier_basis": supplier_basis,
                "searched": "The supplier has no purchase orders."}

    item_text = Item.item_name + " " + func.coalesce(Item.description, "")
    pl_rows = (await s.execute(
        select(PurchaseOrderLine, Item.sku, item_text.label("txt"), Item.base_uom)
        .join(Item, Item.item_id == PurchaseOrderLine.item_id)
        .where(PurchaseOrderLine.po_id.in_(list(pos))))).all()
    base: dict[UUID, str] = {}
    by_line: dict[UUID, POLineRow] = {}
    for pl, sku, txt, base_uom in pl_rows:
        base[pl.item_id] = base_uom
        row = POLineRow(pl.po_line_id, pl.line_number, pl.item_id, sku, txt, pl.quantity, pl.uom, pl.unit_price)
        by_line[pl.po_line_id] = row
        pos[pl.po_id].lines.append(row)
    # Trigram similarity of every invoice description against every candidate item text, in Postgres.
    for il in lines:
        if not il.reported_description:
            continue
        sims = (await s.execute(
            select(PurchaseOrderLine.po_line_id, func.word_similarity(il.reported_description, item_text))
            .join(Item, Item.item_id == PurchaseOrderLine.item_id)
            .where(PurchaseOrderLine.po_id.in_(list(pos))))).all()
        for plid, sim in sims:
            by_line[plid].similarity[il.line_number] = float(sim or 0)
    for plid, q in (await s.execute(
            select(GoodsReceiptLine.po_line_id, func.sum(InvoiceReceiptAllocation.allocated_base_quantity))
            .join(GoodsReceiptLine, GoodsReceiptLine.gr_line_id == InvoiceReceiptAllocation.gr_line_id)
            .join(InvoiceLine, InvoiceLine.invoice_line_id == InvoiceReceiptAllocation.invoice_line_id)
            .where(InvoiceReceiptAllocation.status == "COMMITTED", InvoiceLine.invoice_id != invoice_id,
                   GoodsReceiptLine.po_line_id.in_(list(by_line)))
            .group_by(GoodsReceiptLine.po_line_id))).all():
        by_line[plid].invoiced_base = q or Decimal(0)
    factors: dict = {}
    if base:
        for c in (await s.execute(select(UomConversion).where(UomConversion.item_id.in_(list(base))))).scalars():
            if c.to_uom == base.get(c.item_id):
                factors[(c.item_id, c.from_uom)] = c.conversion_factor
            elif c.from_uom == base.get(c.item_id) and c.conversion_factor:
                factors.setdefault((c.item_id, c.to_uom), Decimal(1) / c.conversion_factor)

    inv_lines = [InvLine(l.line_number, l.reported_sku, l.reported_description, l.quantity, l.uom, l.unit_price) for l in lines]
    res = rank(inv_lines, invoice_date=inv.invoice_date, currency=inv.currency, total=inv.total_amount,
               supplier_id=supplier_id, reported_po=inv.reported_po_number, pos=list(pos.values()),
               base=base, factors=factors, limit=limit)
    res["supplier_basis"] = supplier_basis
    res["searched"] = (f"{len(pos)} PO(s)" + (f" of the supplier (identified by {supplier_basis})" if supplier_basis else "")
                       + (f"; PO numbers similar to {inv.reported_po_number!r}" if inv.reported_po_number else ""))
    return res


async def search_items(s: AsyncSession, text: str, limit: int = 8) -> list[dict]:
    """Items whose name or description is like `text` (trigram), with whether the numbers agree."""
    from app.models import Item
    item_text = Item.item_name + " " + func.coalesce(Item.description, "")
    sim = func.word_similarity(text, item_text)
    rows = (await s.execute(select(Item, sim.label("sim")).where(sim >= 0.2).order_by(sim.desc()).limit(limit))).all()
    return [{"sku": it.sku, "item_name": it.item_name, "description": it.description, "base_uom": it.base_uom,
             "similarity": round(float(sm), 2), "numbers_agree": numbers_agree(text, f"{it.item_name} {it.description or ''}")}
            for it, sm in rows]
