"""Read everything the checks need for one invoice into a Snapshot (read-only)."""

from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.matching.facts import (
    AmendmentFacts, InvoiceFacts, InvoiceLineFacts, OriginalInvoiceFacts, POFacts, POLineFacts,
    ReceiptLineFacts, SignalFacts, Snapshot, SupplierFacts,
)
from app.models import (
    Contract, ContractAmendment, ContractLine, GoodsReceipt, GoodsReceiptLine, Invoice, InvoiceLine,
    InvoiceReceiptAllocation, Item, MatchingRule, PurchaseOrder, PurchaseOrderLine, RiskSignal, Supplier,
    UomConversion, User,
)

RULE_CODES = ("PRICE_TOLERANCE", "QUANTITY_TOLERANCE", "FREIGHT_APPROVAL", "GR_BEFORE_INVOICE")


async def load_snapshot(s: AsyncSession, invoice_id: UUID, today: date | None = None) -> Snapshot:
    inv = await s.get(Invoice, invoice_id)
    if inv is None:
        raise LookupError(f"invoice {invoice_id} not found")
    lines = (await s.execute(select(InvoiceLine).where(InvoiceLine.invoice_id == invoice_id)
                             .order_by(InvoiceLine.line_number))).scalars().all()
    invoice = InvoiceFacts(
        invoice_id=inv.invoice_id, invoice_number=inv.invoice_number, invoice_date=inv.invoice_date,
        currency=inv.currency, subtotal=inv.subtotal, freight_amount=inv.freight_amount or Decimal(0),
        tax_amount=inv.tax_amount or Decimal(0), total_amount=inv.total_amount,
        payment_terms_days=inv.payment_terms_days, status=inv.status, supplier_id=inv.supplier_id,
        reported_supplier_code=inv.reported_supplier_code, reported_supplier_name=inv.reported_supplier_name,
        reported_tax_id=inv.reported_tax_id, reported_bank_account=inv.reported_bank_account,
        reported_ifsc_code=inv.reported_ifsc_code, po_id=inv.po_id, reported_po_number=inv.reported_po_number,
        original_invoice_id=inv.original_invoice_id,
        lines=[InvoiceLineFacts(
            invoice_line_id=l.invoice_line_id, line_number=l.line_number, po_line_id=l.po_line_id,
            reported_po_line_number=l.reported_po_line_number, sku=l.reported_sku, description=l.reported_description,
            quantity=l.quantity, uom=l.uom, unit_price=l.unit_price, tax_rate=l.tax_rate or Decimal(0),
            line_amount=l.line_amount) for l in lines],
    )
    versions: dict = {"invoice": inv.version}

    supplier = None
    if inv.supplier_id:
        sp = await s.get(Supplier, inv.supplier_id)
        if sp:
            supplier = SupplierFacts(supplier_id=sp.supplier_id, supplier_code=sp.supplier_code,
                                     supplier_name=sp.supplier_name, status=sp.status, tax_id=sp.tax_id,
                                     bank_account=sp.bank_account, ifsc_code=sp.ifsc_code)
            versions["supplier"] = sp.version

    po = None
    receipts: list[ReceiptLineFacts] = []
    allocated: dict[UUID, Decimal] = {}
    amendments: list[AmendmentFacts] = []
    factors: dict[tuple[UUID, str], Decimal | None] = {}
    if inv.po_id:
        p = await s.get(PurchaseOrder, inv.po_id)
        rows = (await s.execute(
            select(PurchaseOrderLine, Item).join(Item, Item.item_id == PurchaseOrderLine.item_id)
            .where(PurchaseOrderLine.po_id == inv.po_id).order_by(PurchaseOrderLine.line_number))).all()
        po = POFacts(po_id=p.po_id, po_number=p.po_number, supplier_id=p.supplier_id, buyer_email=p.buyer_email,
                     order_date=p.order_date, currency=p.currency, freight_amount=p.freight_amount or Decimal(0),
                     payment_terms_days=p.payment_terms_days, status=p.status,
                     lines={pl.po_line_id: POLineFacts(
                         po_line_id=pl.po_line_id, line_number=pl.line_number, item_id=pl.item_id, sku=it.sku,
                         base_uom=it.base_uom, quantity=pl.quantity, uom=pl.uom, unit_price=pl.unit_price,
                         tax_rate=pl.tax_rate or Decimal(0), contract_line_id=pl.contract_line_id)
                         for pl, it in rows})
        versions["po"] = p.version

        gr_rows = (await s.execute(
            select(GoodsReceiptLine, GoodsReceipt).join(GoodsReceipt, GoodsReceipt.gr_id == GoodsReceiptLine.gr_id)
            .where(GoodsReceipt.po_id == inv.po_id))).all()
        receipts = [ReceiptLineFacts(
            gr_line_id=gl.gr_line_id, gr_number=g.gr_number, receipt_date=g.receipt_date, status=g.status,
            po_line_id=gl.po_line_id, net_quantity=gl.received_quantity - gl.rejected_quantity - gl.returned_quantity,
            uom=gl.uom) for gl, g in gr_rows]
        versions["goods_receipts"] = {g.gr_number: g.version for _, g in gr_rows}

        # base quantity already approved on OTHER invoices, per PO line
        alloc_rows = (await s.execute(
            select(GoodsReceiptLine.po_line_id, func.sum(InvoiceReceiptAllocation.allocated_base_quantity))
            .join(GoodsReceiptLine, GoodsReceiptLine.gr_line_id == InvoiceReceiptAllocation.gr_line_id)
            .join(InvoiceLine, InvoiceLine.invoice_line_id == InvoiceReceiptAllocation.invoice_line_id)
            .where(InvoiceReceiptAllocation.status == "COMMITTED", InvoiceLine.invoice_id != invoice_id,
                   GoodsReceiptLine.po_line_id.in_(list(po.lines)))
            .group_by(GoodsReceiptLine.po_line_id))).all()
        allocated = {pid: qty or Decimal(0) for pid, qty in alloc_rows}

        contract_line_ids = [pl.contract_line_id for pl in po.lines.values() if pl.contract_line_id]
        if contract_line_ids:
            am_rows = (await s.execute(
                select(ContractAmendment, ContractLine, Contract, User)
                .join(ContractLine, ContractLine.contract_line_id == ContractAmendment.contract_line_id)
                .join(Contract, Contract.contract_id == ContractLine.contract_id)
                .join(User, User.user_id == ContractAmendment.approved_by)
                .where(ContractAmendment.contract_line_id.in_(contract_line_ids)))).all()
            amendments = [AmendmentFacts(
                amendment_id=a.amendment_id, contract_line_id=a.contract_line_id, contract_number=c.contract_number,
                revised_unit_price=a.revised_unit_price, uom=cl.uom, effective_from=a.effective_from,
                effective_to=a.effective_to, status=a.status, approved_by=u.email, reason=a.reason)
                for a, cl, c, u in am_rows]

        # every (item, unit) pair the checks may need, converted to the item's base unit
        items = {pl.item_id: pl.base_uom for pl in po.lines.values()}
        conv = (await s.execute(select(UomConversion).where(UomConversion.item_id.in_(list(items))))).scalars().all()
        for c in conv:
            base = items[c.item_id]
            if c.to_uom == base:
                factors[(c.item_id, c.from_uom)] = c.conversion_factor
            elif c.from_uom == base and c.conversion_factor:
                factors.setdefault((c.item_id, c.to_uom), Decimal(1) / c.conversion_factor)

    rules = {}
    for r in (await s.execute(select(MatchingRule).where(
            MatchingRule.rule_code.in_(RULE_CODES), MatchingRule.is_active.is_(True))
            .order_by(MatchingRule.version))).scalars():
        rules[r.rule_code] = {"params": r.rule_parameters or {}, "version": r.version, "rule_id": r.rule_id}

    sigs = (await s.execute(select(RiskSignal).where(RiskSignal.invoice_id == invoice_id,
                                                     RiskSignal.status == "OPEN"))).scalars().all()
    signals = [SignalFacts(signal_id=x.signal_id, code=x.signal_code, severity=x.severity, explanation=x.explanation)
               for x in sigs]

    original = None
    if inv.original_invoice_id:
        o = await s.get(Invoice, inv.original_invoice_id)
        if o:
            original = OriginalInvoiceFacts(invoice_id=o.invoice_id, invoice_number=o.invoice_number, status=o.status)

    return Snapshot(invoice=invoice, supplier=supplier, po=po, receipts=receipts, allocated_base=allocated,
                    amendments=amendments, factors=factors, rules=rules, signals=signals, original=original,
                    today=today or datetime.now(timezone.utc).date(), versions=versions)
