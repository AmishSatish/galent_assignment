"""Lookups and writes for the ERP, invoice and email tables.

Lookups never create master records. Writes are plain ORM inserts/updates inside the
caller's transaction; the persistence handlers decide what to write.
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Contract, ContractLine, Email, EmailReference, GoodsReceipt, GoodsReceiptLine, Invoice, InvoiceLine,
    Item, MatchingRule, PurchaseOrder, PurchaseOrderLine, Supplier, SupplierContact, UomConversion, User,
)


def snapshot(obj: Any, exclude: set[str] | None = None) -> dict:
    """Column values of an ORM object as a JSON-friendly dict (for before/after audit)."""
    exclude = exclude or set()
    out = {}
    for attr in inspect(obj).mapper.column_attrs:
        if attr.key in exclude:
            continue
        value = getattr(obj, attr.key)
        if isinstance(value, (UUID, Decimal, date)):
            value = str(value) if not isinstance(value, date) else value.isoformat()
        out[attr.key] = value
    return out


# --- master data ----------------------------------------------------------------


async def supplier_by_code(s: AsyncSession, code: str, lock: bool = False) -> Supplier | None:
    q = select(Supplier).where(Supplier.supplier_code == code)
    if lock:
        q = q.with_for_update()
    return (await s.execute(q)).scalar_one_or_none()


async def supplier_by_tax_id(s: AsyncSession, tax_id: str) -> Supplier | None:
    return (await s.execute(select(Supplier).where(func.upper(Supplier.tax_id) == tax_id.upper()).limit(1))
            ).scalar_one_or_none()


async def contacts_for(s: AsyncSession, supplier_id: UUID) -> list[SupplierContact]:
    return list((await s.execute(
        select(SupplierContact).where(SupplierContact.supplier_id == supplier_id)
    )).scalars().all())


async def contact_by_email(s: AsyncSession, supplier_id: UUID, email: str) -> SupplierContact | None:
    return (await s.execute(select(SupplierContact).where(
        SupplierContact.supplier_id == supplier_id, func.lower(SupplierContact.email) == email.lower()
    ).with_for_update())).scalar_one_or_none()


async def verified_contact_by_email(s: AsyncSession, email: str) -> SupplierContact | None:
    return (await s.execute(select(SupplierContact).where(
        func.lower(SupplierContact.email) == email.lower(),
        SupplierContact.is_verified.is_(True), SupplierContact.is_active.is_(True),
    ).limit(1))).scalar_one_or_none()


async def contacts_by_email(s: AsyncSession, email: str) -> list[SupplierContact]:
    return list((await s.execute(
        select(SupplierContact).where(func.lower(SupplierContact.email) == email.lower())
    )).scalars().all())


async def all_contact_domains(s: AsyncSession) -> dict[str, set[UUID]]:
    """domain -> supplier ids (for look-alike sender detection)."""
    rows = (await s.execute(select(SupplierContact.email, SupplierContact.supplier_id)
                            .where(SupplierContact.is_active.is_(True)))).all()
    out: dict[str, set[UUID]] = {}
    for email, sid in rows:
        if "@" in email:
            out.setdefault(email.rsplit("@", 1)[1].lower(), set()).add(sid)
    return out


async def active_user_by_email(s: AsyncSession, email: str) -> User | None:
    return (await s.execute(select(User).where(func.lower(User.email) == email.lower(),
                                               User.is_active.is_(True)))).scalar_one_or_none()


async def user_by_email(s: AsyncSession, email: str) -> User | None:
    return (await s.execute(select(User).where(func.lower(User.email) == email.lower()).with_for_update())
            ).scalar_one_or_none()


async def item_by_sku(s: AsyncSession, sku: str, lock: bool = False) -> Item | None:
    q = select(Item).where(Item.sku == sku)
    if lock:
        q = q.with_for_update()
    return (await s.execute(q)).scalar_one_or_none()


async def uom_conversion(s: AsyncSession, item_id: UUID, from_uom: str, to_uom: str) -> UomConversion | None:
    return (await s.execute(select(UomConversion).where(
        UomConversion.item_id == item_id, UomConversion.from_uom == from_uom, UomConversion.to_uom == to_uom
    ).with_for_update())).scalar_one_or_none()


async def conversion_factor(s: AsyncSession, item_id: UUID, from_uom: str, to_uom: str) -> Decimal | None:
    if from_uom == to_uom:
        return Decimal(1)
    direct = (await s.execute(select(UomConversion.conversion_factor).where(
        UomConversion.item_id == item_id, UomConversion.from_uom == from_uom, UomConversion.to_uom == to_uom
    ))).scalar_one_or_none()
    if direct is not None:
        return direct
    reverse = (await s.execute(select(UomConversion.conversion_factor).where(
        UomConversion.item_id == item_id, UomConversion.from_uom == to_uom, UomConversion.to_uom == from_uom
    ))).scalar_one_or_none()
    return (Decimal(1) / reverse) if reverse else None


async def latest_rule_version(s: AsyncSession, rule_code: str) -> int:
    return (await s.execute(select(func.coalesce(func.max(MatchingRule.version), 0))
                            .where(MatchingRule.rule_code == rule_code))).scalar_one()


async def deactivate_rule(s: AsyncSession, rule_code: str) -> None:
    for rule in (await s.execute(select(MatchingRule).where(
            MatchingRule.rule_code == rule_code, MatchingRule.is_active.is_(True)))).scalars():
        rule.is_active = False


async def active_rule(s: AsyncSession, rule_code: str) -> MatchingRule | None:
    return (await s.execute(select(MatchingRule).where(
        MatchingRule.rule_code == rule_code, MatchingRule.is_active.is_(True)
    ).order_by(MatchingRule.version.desc()).limit(1))).scalar_one_or_none()


# --- contracts / POs / GRs ---------------------------------------------------------


async def contract_by_number(s: AsyncSession, number: str, lock: bool = False) -> Contract | None:
    q = select(Contract).where(Contract.contract_number == number)
    if lock:
        q = q.with_for_update()
    return (await s.execute(q)).scalar_one_or_none()


async def contract_lines(s: AsyncSession, contract_id: UUID) -> list[ContractLine]:
    return list((await s.execute(select(ContractLine).where(ContractLine.contract_id == contract_id)))
                .scalars().all())


async def contract_line_for(s: AsyncSession, contract_number: str, item_id: UUID) -> ContractLine | None:
    return (await s.execute(
        select(ContractLine).join(Contract, Contract.contract_id == ContractLine.contract_id)
        .where(Contract.contract_number == contract_number, ContractLine.item_id == item_id).limit(1)
    )).scalar_one_or_none()


async def po_by_number(s: AsyncSession, number: str, lock: bool = False) -> PurchaseOrder | None:
    q = select(PurchaseOrder).where(PurchaseOrder.po_number == number)
    if lock:
        q = q.with_for_update()
    return (await s.execute(q)).scalar_one_or_none()


async def po_lines(s: AsyncSession, po_id: UUID) -> list[PurchaseOrderLine]:
    return list((await s.execute(select(PurchaseOrderLine).where(PurchaseOrderLine.po_id == po_id)
                                 .order_by(PurchaseOrderLine.line_number))).scalars().all())


async def gr_by_number(s: AsyncSession, number: str, lock: bool = False) -> GoodsReceipt | None:
    q = select(GoodsReceipt).where(GoodsReceipt.gr_number == number)
    if lock:
        q = q.with_for_update()
    return (await s.execute(q)).scalar_one_or_none()


async def gr_lines(s: AsyncSession, gr_id: UUID) -> list[GoodsReceiptLine]:
    return list((await s.execute(select(GoodsReceiptLine).where(GoodsReceiptLine.gr_id == gr_id)))
                .scalars().all())


async def received_lines_for_po(s: AsyncSession, po_id: UUID) -> list[GoodsReceiptLine]:
    """Receipt lines on non-reversed, non-cancelled GRs of this PO."""
    return list((await s.execute(
        select(GoodsReceiptLine).join(GoodsReceipt, GoodsReceipt.gr_id == GoodsReceiptLine.gr_id)
        .where(GoodsReceipt.po_id == po_id, GoodsReceipt.status.in_(["POSTED", "PENDING_INSPECTION"]))
    )).scalars().all())


# --- invoices / emails -----------------------------------------------------------------


async def invoices_by_normalized(s: AsyncSession, supplier_id: UUID, normalized: str) -> list[Invoice]:
    return list((await s.execute(select(Invoice).where(
        Invoice.supplier_id == supplier_id, Invoice.invoice_number_normalized == normalized,
        Invoice.status != "SUPERSEDED",
    ))).scalars().all())


async def near_duplicate_invoices(s: AsyncSession, supplier_id: UUID, normalized: str, total: Decimal,
                                  invoice_date: date, total_pct: Decimal, days: int) -> list[Invoice]:
    tolerance = (total * total_pct / Decimal(100)).copy_abs()
    return list((await s.execute(select(Invoice).where(
        Invoice.supplier_id == supplier_id,
        Invoice.invoice_number_normalized != normalized,
        Invoice.total_amount.between(total - tolerance, total + tolerance),
        Invoice.invoice_date.between(invoice_date - timedelta(days=days), invoice_date + timedelta(days=days)),
        Invoice.status != "SUPERSEDED",
    ).limit(10))).scalars().all())


async def invoice_by_normalized_any(s: AsyncSession, normalized: str) -> list[Invoice]:
    return list((await s.execute(select(Invoice).where(Invoice.invoice_number_normalized == normalized)
                                 .limit(5))).scalars().all())


async def invoice_lines(s: AsyncSession, invoice_id: UUID) -> list[InvoiceLine]:
    return list((await s.execute(select(InvoiceLine).where(InvoiceLine.invoice_id == invoice_id)
                                 .order_by(InvoiceLine.line_number))).scalars().all())


async def email_by_message_id(s: AsyncSession, message_id: str) -> Email | None:
    return (await s.execute(select(Email).where(Email.message_id == message_id))).scalar_one_or_none()


def add(s: AsyncSession, obj: Any) -> Any:
    s.add(obj)
    return obj


__all__ = [
    "snapshot", "add", "Supplier", "SupplierContact", "Item", "UomConversion", "MatchingRule", "User",
    "Contract", "ContractLine", "PurchaseOrder", "PurchaseOrderLine", "GoodsReceipt", "GoodsReceiptLine",
    "Invoice", "InvoiceLine", "Email", "EmailReference",
]
