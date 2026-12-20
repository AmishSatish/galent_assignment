"""Deterministic writes, one handler per document type.

Each handler runs inside the record's single transaction. It never commits, never calls
an LLM, and lookups never create master records. Rules:
  * a missing parent raises DependencyMissing: the record waits only while that parent is still
    queued (same upload or an earlier one); otherwise it fails at once
  * changes to supplier bank / IFSC / tax ID / beneficiary, or to a contact's phone or
    verification, are held for a person (REVIEW_REQUIRED), never applied
  * risk signals are advisory: they are returned, never used to block a write
"""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.ingestion.normalize import email_domain, normalize_invoice_number
from app.ingestion.persistence import detectors
from app.models import ContractAmendment, IncomingRecord
from app.repositories import audit, domain as repo, records as records_repo
from app.repositories.signals import SignalSpec
from app.schemas import documents as d

SENSITIVE_SUPPLIER_FIELDS = {"tax_id", "bank_account", "ifsc_code", "beneficiary_name"}
SENSITIVE_CONTACT_FIELDS = {"phone", "is_verified"}


class DependencyMissing(Exception):
    """A parent record (supplier, item, PO ...) is not in the database yet.

    `parent_type`, `key` and `value` say which ERP record would satisfy it, so the pipeline can
    tell "still queued: wait" from "never sent: fail now".
    """

    def __init__(self, message: str, parent_type: str | None = None, key: str | None = None,
                 value: str | None = None):
        super().__init__(message)
        self.parent_type, self.key, self.value = parent_type, key, value


class DataError(Exception):
    """The document is valid JSON but inconsistent with ERP data (final failure)."""


@dataclass
class PersistResult:
    status: str = "PROCESSED"           # PROCESSED or REVIEW_REQUIRED
    remarks: str = ""
    review_reason: str | None = None
    review_details: dict | None = None
    signals: list[SignalSpec] = field(default_factory=list)
    entity: dict[str, Any] = field(default_factory=dict)
    invoice_id: UUID | None = None


@dataclass
class Ctx:
    session: AsyncSession
    record: IncomingRecord
    trace_id: str
    overrides: dict = field(default_factory=dict)  # human review decisions, e.g. duplicate_cleared

    @property
    def record_id(self) -> UUID:
        return self.record.record_id

    def audit(self, action: str, *, before=None, after=None, details=None, invoice_id=None) -> None:
        audit.add(self.session, action=action, record_id=self.record_id, trace_id=self.trace_id,
                  before=before, after=after, details=details or {}, invoice_id=invoice_id)


def _apply(obj: Any, values: dict) -> dict[str, tuple[Any, Any]]:
    """Set changed attributes; return {field: (old, new)}."""
    changed = {}
    for key, new in values.items():
        old = getattr(obj, key)
        if isinstance(old, Decimal) and new is not None:
            same = Decimal(old) == Decimal(new)
        else:
            same = old == new
        if not same:
            changed[key] = (old, new)
            setattr(obj, key, new)
    return changed


def _plain(changes: dict[str, tuple[Any, Any]], idx: int) -> dict:
    return {k: (str(v[idx]) if isinstance(v[idx], (Decimal, UUID)) else
                v[idx].isoformat() if hasattr(v[idx], "isoformat") else v[idx]) for k, v in changes.items()}


def _hold(reason: str, held_because: str, details: dict, signals: list[SignalSpec]) -> PersistResult:
    return PersistResult(status="REVIEW_REQUIRED", remarks=held_because, review_reason=reason,
                         review_details={"held_because": held_because, **details}, signals=signals)


# =============================================================================
# INTERNAL (ERP) document types
# =============================================================================


async def supplier(ctx: Ctx, doc: d.SupplierDoc) -> PersistResult:
    s = ctx.session
    values = doc.model_dump(exclude={"document_type"})
    existing = await repo.supplier_by_code(s, doc.supplier_code, lock=True)
    if existing is None:
        new = repo.add(s, repo.Supplier(**values, version=1))
        await s.flush()
        ctx.audit("SUPPLIER_CREATED", after=repo.snapshot(new))
        return PersistResult(remarks=f"Supplier {doc.supplier_code} created", entity={"supplier_id": str(new.supplier_id)},
                             signals=[SignalSpec("NEW_SUPPLIER_DETAILS", "LOW", "New supplier created from the ERP feed.",
                                                 "erp_new_supplier", supplier_id=new.supplier_id,
                                                 evidence={"supplier_code": doc.supplier_code})])

    current = repo.snapshot(existing)
    changed = {k for k, v in values.items() if str(current.get(k)) != str(v)}
    sensitive = changed & SENSITIVE_SUPPLIER_FIELDS
    if sensitive:
        return _hold(
            "MASTER_DATA_CHANGE",
            f"Change to {', '.join(sorted(sensitive))} of supplier {doc.supplier_code} needs supplier-master approval "
            f"with a callback to a contact on file (Phase 2). Nothing was changed; payments keep using the details on file.",
            {"table": "suppliers", "key": {"supplier_code": doc.supplier_code},
             "current": {k: current.get(k) for k in sorted(changed)},
             "requested": {k: values[k] for k in sorted(changed)}, "changed_fields": sorted(changed)},
            [SignalSpec("BANK_DETAILS_CHANGE_REQUEST", "HIGH",
                        f"ERP feed requests a change to {', '.join(sorted(sensitive))} for supplier {doc.supplier_code}.",
                        "erp_supplier_sensitive_change", supplier_id=existing.supplier_id,
                        evidence={"changed_fields": sorted(sensitive),
                                  "current_bank_account": detectors.mask_account(existing.bank_account),
                                  "requested_bank_account": detectors.mask_account(values.get("bank_account"))})],
        )
    if not changed:
        return PersistResult(remarks=f"Supplier {doc.supplier_code}: no changes", entity={"supplier_id": str(existing.supplier_id)})
    before = repo.snapshot(existing)
    _apply(existing, {k: values[k] for k in changed})
    existing.version += 1
    ctx.audit("SUPPLIER_UPDATED", before=before, after=repo.snapshot(existing))
    return PersistResult(remarks=f"Supplier {doc.supplier_code} updated ({', '.join(sorted(changed))}), version {existing.version}",
                         entity={"supplier_id": str(existing.supplier_id)})


async def supplier_contact(ctx: Ctx, doc: d.SupplierContactDoc) -> PersistResult:
    s = ctx.session
    sup = await repo.supplier_by_code(s, doc.supplier_code)
    if sup is None:
        raise DependencyMissing(f"supplier {doc.supplier_code}", "SUPPLIER", "supplier_code", doc.supplier_code)
    values = doc.model_dump(exclude={"document_type", "supplier_code"})
    contact = await repo.contact_by_email(s, sup.supplier_id, doc.email)
    if contact is None:
        others = await repo.contacts_for(s, sup.supplier_id)
        new = repo.add(s, repo.SupplierContact(supplier_id=sup.supplier_id, **values, version=1))
        await s.flush()
        ctx.audit("SUPPLIER_CONTACT_CREATED", after=repo.snapshot(new))
        signals = []
        if doc.is_verified and others:
            signals.append(SignalSpec(
                "NEW_SUPPLIER_DETAILS", "MEDIUM",
                f"New verified contact {doc.email} added to existing supplier {doc.supplier_code}. Verified contacts are "
                f"used for bank-change callbacks; confirm this contact is genuine.",
                "erp_new_verified_contact", supplier_id=sup.supplier_id, evidence={"email": doc.email}))
        return PersistResult(remarks=f"Contact {doc.email} created for {doc.supplier_code}",
                             entity={"contact_id": str(new.contact_id)}, signals=signals)

    current = repo.snapshot(contact)
    changed = {k for k, v in values.items() if k != "email" and current.get(k) != v}
    sensitive = changed & SENSITIVE_CONTACT_FIELDS
    if sensitive:
        return _hold(
            "MASTER_DATA_CHANGE",
            f"Change to {', '.join(sorted(sensitive))} of contact {doc.email} ({doc.supplier_code}) needs supplier-master "
            f"approval (Phase 2): this contact may be used for bank-change callbacks. Nothing was changed.",
            {"table": "supplier_contacts", "key": {"supplier_code": doc.supplier_code, "email": doc.email},
             "current": {k: current.get(k) for k in sorted(changed)},
             "requested": {k: values[k] for k in sorted(changed)}, "changed_fields": sorted(changed)},
            [SignalSpec("MASTER_DATA_CHANGE_REQUEST", "HIGH",
                        f"ERP feed requests a change to {', '.join(sorted(sensitive))} of contact {doc.email}.",
                        "erp_contact_sensitive_change", supplier_id=sup.supplier_id,
                        evidence={"changed_fields": sorted(sensitive)})],
        )
    if not changed:
        return PersistResult(remarks=f"Contact {doc.email}: no changes", entity={"contact_id": str(contact.contact_id)})
    before = repo.snapshot(contact)
    _apply(contact, {k: values[k] for k in changed})
    contact.version += 1
    ctx.audit("SUPPLIER_CONTACT_UPDATED", before=before, after=repo.snapshot(contact))
    return PersistResult(remarks=f"Contact {doc.email} updated ({', '.join(sorted(changed))})",
                         entity={"contact_id": str(contact.contact_id)})


async def item(ctx: Ctx, doc: d.ItemDoc) -> PersistResult:
    s = ctx.session
    values = doc.model_dump(exclude={"document_type"})
    existing = await repo.item_by_sku(s, doc.sku, lock=True)
    if existing is None:
        new = repo.add(s, repo.Item(**values))
        await s.flush()
        ctx.audit("ITEM_CREATED", after=repo.snapshot(new))
        return PersistResult(remarks=f"Item {doc.sku} created", entity={"item_id": str(new.item_id)})
    before = repo.snapshot(existing)
    changes = _apply(existing, values)
    if changes:
        ctx.audit("ITEM_UPDATED", before=before, after=repo.snapshot(existing))
    return PersistResult(remarks=f"Item {doc.sku} " + ("updated" if changes else "unchanged"),
                         entity={"item_id": str(existing.item_id)})


async def uom_conversion(ctx: Ctx, doc: d.UomConversionDoc) -> PersistResult:
    s = ctx.session
    itm = await repo.item_by_sku(s, doc.sku)
    if itm is None:
        raise DependencyMissing(f"item {doc.sku}", "ITEM", "sku", doc.sku)
    existing = await repo.uom_conversion(s, itm.item_id, doc.from_uom, doc.to_uom)
    if existing is None:
        new = repo.add(s, repo.UomConversion(item_id=itm.item_id, from_uom=doc.from_uom, to_uom=doc.to_uom,
                                             conversion_factor=doc.conversion_factor))
        await s.flush()
        ctx.audit("UOM_CONVERSION_CREATED", after=repo.snapshot(new))
        return PersistResult(remarks=f"UoM {doc.sku}: 1 {doc.from_uom} = {doc.conversion_factor} {doc.to_uom}",
                             entity={"conversion_id": str(new.conversion_id)})
    before = repo.snapshot(existing)
    changes = _apply(existing, {"conversion_factor": doc.conversion_factor})
    if changes:
        ctx.audit("UOM_CONVERSION_UPDATED", before=before, after=repo.snapshot(existing))
    return PersistResult(remarks=f"UoM {doc.sku} {doc.from_uom}->{doc.to_uom} " + ("updated" if changes else "unchanged"),
                         entity={"conversion_id": str(existing.conversion_id)})


async def matching_rule(ctx: Ctx, doc: d.MatchingRuleDoc) -> PersistResult:
    s = ctx.session
    version = await repo.latest_rule_version(s, doc.rule_code) + 1
    if doc.is_active:
        await repo.deactivate_rule(s, doc.rule_code)
    new = repo.add(s, repo.MatchingRule(rule_code=doc.rule_code, rule_description=doc.rule_description,
                                        rule_parameters=doc.rule_parameters, effective_from=doc.effective_from,
                                        is_active=doc.is_active, version=version))
    await s.flush()
    ctx.audit("MATCHING_RULE_VERSION_CREATED", after=repo.snapshot(new))
    return PersistResult(remarks=f"Rule {doc.rule_code} version {version}", entity={"rule_id": str(new.rule_id)})


async def user(ctx: Ctx, doc: d.UserDoc) -> PersistResult:
    s = ctx.session
    values = doc.model_dump(exclude={"document_type"})
    existing = await repo.user_by_email(s, doc.email)
    if existing is None:
        new = repo.add(s, repo.User(**values))
        await s.flush()
        ctx.audit("USER_CREATED", after=repo.snapshot(new))
        return PersistResult(remarks=f"User {doc.email} created", entity={"user_id": str(new.user_id)})
    before = repo.snapshot(existing)
    changes = _apply(existing, values)
    if changes:
        ctx.audit("USER_UPDATED", before=before, after=repo.snapshot(existing))
    return PersistResult(remarks=f"User {doc.email} " + ("updated" if changes else "unchanged"),
                         entity={"user_id": str(existing.user_id)})


async def contract(ctx: Ctx, doc: d.ContractDoc) -> PersistResult:
    s = ctx.session
    sup = await repo.supplier_by_code(s, doc.supplier_code)
    if sup is None:
        raise DependencyMissing(f"supplier {doc.supplier_code}", "SUPPLIER", "supplier_code", doc.supplier_code)
    items = {}
    for line in doc.lines:
        itm = await repo.item_by_sku(s, line.sku)
        if itm is None:
            raise DependencyMissing(f"item {line.sku}", "ITEM", "sku", line.sku)
        items[line.sku] = itm
    header = doc.model_dump(exclude={"document_type", "lines", "supplier_code"})
    existing = await repo.contract_by_number(s, doc.contract_number, lock=True)
    if existing is None:
        c = repo.add(s, repo.Contract(**header, supplier_id=sup.supplier_id, source_record_id=ctx.record_id, version=1))
        await s.flush()
        for line in doc.lines:
            repo.add(s, repo.ContractLine(contract_id=c.contract_id, item_id=items[line.sku].item_id,
                                          **line.model_dump(exclude={"sku"})))
        await s.flush()
        ctx.audit("CONTRACT_CREATED", after={**repo.snapshot(c), "lines": len(doc.lines)})
        return PersistResult(remarks=f"Contract {doc.contract_number} created with {len(doc.lines)} lines",
                             entity={"contract_id": str(c.contract_id)})

    before = {**repo.snapshot(existing), "lines": [repo.snapshot(l) for l in await repo.contract_lines(s, existing.contract_id)]}
    header_changes = _apply(existing, {**header, "supplier_id": sup.supplier_id})
    current_lines = {(l.item_id, l.uom): l for l in await repo.contract_lines(s, existing.contract_id)}
    line_changes = 0
    for line in doc.lines:
        values = line.model_dump(exclude={"sku"})
        key = (items[line.sku].item_id, line.uom)
        if key in current_lines:
            line_changes += bool(_apply(current_lines[key], values))
        else:
            repo.add(s, repo.ContractLine(contract_id=existing.contract_id, item_id=items[line.sku].item_id, **values))
            line_changes += 1
    if not header_changes and not line_changes:
        return PersistResult(remarks=f"Contract {doc.contract_number}: no changes", entity={"contract_id": str(existing.contract_id)})
    existing.version += 1
    existing.source_record_id = ctx.record_id
    await s.flush()
    after = {**repo.snapshot(existing), "lines": [repo.snapshot(l) for l in await repo.contract_lines(s, existing.contract_id)]}
    ctx.audit("CONTRACT_UPDATED", before=before, after=after)
    return PersistResult(remarks=f"Contract {doc.contract_number} updated, version {existing.version}",
                         entity={"contract_id": str(existing.contract_id)})


async def contract_amendment(ctx: Ctx, doc: d.ContractAmendmentDoc) -> PersistResult:
    s = ctx.session
    itm = await repo.item_by_sku(s, doc.sku)
    if itm is None:
        raise DependencyMissing(f"item {doc.sku}", "ITEM", "sku", doc.sku)
    if await repo.contract_by_number(s, doc.contract_number) is None:
        raise DependencyMissing(f"contract {doc.contract_number}", "CONTRACT", "contract_number", doc.contract_number)
    line = await repo.contract_line_for(s, doc.contract_number, itm.item_id)
    if line is None:
        raise DataError(f"contract {doc.contract_number} has no line for item {doc.sku}")
    approver = await repo.active_user_by_email(s, doc.approved_by_email)
    if approver is None:
        raise DependencyMissing(f"user {doc.approved_by_email}", "USER", "email", doc.approved_by_email)
    new = repo.add(s, ContractAmendment(
        contract_line_id=line.contract_line_id, revised_unit_price=doc.revised_unit_price,
        effective_from=doc.effective_from, effective_to=doc.effective_to, reason=doc.reason,
        approved_by=approver.user_id, approved_at=doc.approved_at, status=doc.status,
        source_record_id=ctx.record_id))
    await s.flush()
    ctx.audit("CONTRACT_AMENDMENT_CREATED", after=repo.snapshot(new))
    return PersistResult(remarks=f"Amendment for {doc.contract_number}/{doc.sku}: price {doc.revised_unit_price} "
                                 f"from {doc.effective_from}", entity={"amendment_id": str(new.amendment_id)})


async def purchase_order(ctx: Ctx, doc: d.PurchaseOrderDoc) -> PersistResult:
    s = ctx.session
    sup = await repo.supplier_by_code(s, doc.supplier_code)
    if sup is None:
        raise DependencyMissing(f"supplier {doc.supplier_code}", "SUPPLIER", "supplier_code", doc.supplier_code)
    if await repo.active_user_by_email(s, doc.buyer_email) is None:
        raise DependencyMissing(f"buyer {doc.buyer_email} (an active user)", "USER", "email", doc.buyer_email)
    resolved = []
    notes = []
    for line in doc.lines:
        itm = await repo.item_by_sku(s, line.sku)
        if itm is None:
            raise DependencyMissing(f"item {line.sku}", "ITEM", "sku", line.sku)
        cline_id = None
        if line.contract_number:
            cline = await repo.contract_line_for(s, line.contract_number, itm.item_id)
            if cline is None:
                notes.append(f"line {line.line_number}: no contract line {line.contract_number}/{line.sku}")
            else:
                cline_id = cline.contract_line_id
        resolved.append((line, itm.item_id, cline_id))
    header = doc.model_dump(exclude={"document_type", "lines", "supplier_code"})
    existing = await repo.po_by_number(s, doc.po_number, lock=True)

    def line_values(line, item_id, cline_id):
        return {**line.model_dump(exclude={"sku", "contract_number", "line_number"}),
                "item_id": item_id, "contract_line_id": cline_id}

    if existing is None:
        po = repo.add(s, repo.PurchaseOrder(**header, supplier_id=sup.supplier_id, source_record_id=ctx.record_id,
                                            version=1, processing_status="PENDING"))
        await s.flush()
        for line, item_id, cline_id in resolved:
            repo.add(s, repo.PurchaseOrderLine(po_id=po.po_id, line_number=line.line_number,
                                               **line_values(line, item_id, cline_id)))
        await s.flush()
        ctx.audit("PO_CREATED", after={**repo.snapshot(po), "lines": len(resolved)}, details={"notes": notes})
        return PersistResult(remarks=f"PO {doc.po_number} created with {len(resolved)} lines" +
                             (f" ({'; '.join(notes)})" if notes else ""), entity={"po_id": str(po.po_id)})

    old_lines = {l.line_number: l for l in await repo.po_lines(s, existing.po_id)}
    before = {**repo.snapshot(existing), "lines": [repo.snapshot(l) for l in old_lines.values()]}
    header_changes = _apply(existing, {**header, "supplier_id": sup.supplier_id})
    line_changes = 0
    for line, item_id, cline_id in resolved:
        if line.line_number in old_lines:
            line_changes += bool(_apply(old_lines[line.line_number], line_values(line, item_id, cline_id)))
        else:
            repo.add(s, repo.PurchaseOrderLine(po_id=existing.po_id, line_number=line.line_number,
                                               **line_values(line, item_id, cline_id)))
            line_changes += 1
    missing = sorted(set(old_lines) - {l.line_number for l in doc.lines})
    if missing:
        notes.append(f"lines {missing} are not in the new version and were left unchanged")
    if not header_changes and not line_changes:
        return PersistResult(remarks=f"PO {doc.po_number}: no changes", entity={"po_id": str(existing.po_id)})
    existing.version += 1
    existing.source_record_id = ctx.record_id
    await s.flush()
    after = {**repo.snapshot(existing), "lines": [repo.snapshot(l) for l in await repo.po_lines(s, existing.po_id)]}
    ctx.audit("PO_UPDATED", before=before, after=after, details={"notes": notes})
    return PersistResult(remarks=f"PO {doc.po_number} updated, version {existing.version}" +
                         (f" ({'; '.join(notes)})" if notes else ""), entity={"po_id": str(existing.po_id)})


async def _recompute_po_status(ctx: Ctx, po) -> str | None:
    """OPEN / PARTIALLY_RECEIVED / FULLY_RECEIVED from net received quantities (in PO units)."""
    if po.status in ("CLOSED", "CANCELLED"):
        return None
    s = ctx.session
    lines = await repo.po_lines(s, po.po_id)
    received = await repo.received_lines_for_po(s, po.po_id)
    by_line: dict[UUID, Decimal] = {}
    for line in lines:
        total = Decimal(0)
        for r in (r for r in received if r.po_line_id == line.po_line_id):
            factor = await repo.conversion_factor(s, line.item_id, r.uom, line.uom)
            if factor is None:
                return None  # cannot compare units; leave status as is
            total += (r.received_quantity - r.rejected_quantity - r.returned_quantity) * factor
        by_line[line.po_line_id] = total
    if all(by_line[l.po_line_id] >= l.quantity for l in lines):
        status = "FULLY_RECEIVED"
    elif any(v > 0 for v in by_line.values()):
        status = "PARTIALLY_RECEIVED"
    else:
        status = "OPEN"
    if status != po.status:
        before = po.status
        po.status = status
        ctx.audit("PO_STATUS_RECOMPUTED", before={"status": before}, after={"status": status},
                  details={"po_number": po.po_number})
    return status


async def goods_receipt(ctx: Ctx, doc: d.GoodsReceiptDoc) -> PersistResult:
    s = ctx.session
    po = await repo.po_by_number(s, doc.po_number, lock=True)
    if po is None:
        raise DependencyMissing(f"PO {doc.po_number}", "PO", "po_number", doc.po_number)
    po_lines = {l.line_number: l for l in await repo.po_lines(s, po.po_id)}
    for line in doc.lines:
        if line.po_line_number not in po_lines:
            raise DataError(f"PO {doc.po_number} has no line {line.po_line_number}")
    header = {"receipt_date": doc.receipt_date, "status": doc.status}
    existing = await repo.gr_by_number(s, doc.gr_number, lock=True)

    def values(line):
        return {"received_quantity": line.received_quantity, "rejected_quantity": line.rejected_quantity,
                "returned_quantity": line.returned_quantity, "uom": line.uom}

    if existing is None:
        gr = repo.add(s, repo.GoodsReceipt(gr_number=doc.gr_number, po_id=po.po_id, **header,
                                           source_record_id=ctx.record_id, version=1, processing_status="PENDING"))
        await s.flush()
        for line in doc.lines:
            repo.add(s, repo.GoodsReceiptLine(gr_id=gr.gr_id, po_line_id=po_lines[line.po_line_number].po_line_id,
                                              **values(line)))
        await s.flush()
        ctx.audit("GR_CREATED", after={**repo.snapshot(gr), "lines": len(doc.lines)})
        status = await _recompute_po_status(ctx, po)
        return PersistResult(remarks=f"GR {doc.gr_number} created for {doc.po_number}" +
                             (f"; PO now {status}" if status else ""), entity={"gr_id": str(gr.gr_id)})

    if existing.po_id != po.po_id:
        raise DataError(f"GR {doc.gr_number} already exists for a different PO")
    old = {l.po_line_id: l for l in await repo.gr_lines(s, existing.gr_id)}
    before = {**repo.snapshot(existing), "lines": [repo.snapshot(l) for l in old.values()]}
    changes = bool(_apply(existing, header))
    for line in doc.lines:
        pl_id = po_lines[line.po_line_number].po_line_id
        if pl_id in old:
            changes |= bool(_apply(old[pl_id], values(line)))
        else:
            repo.add(s, repo.GoodsReceiptLine(gr_id=existing.gr_id, po_line_id=pl_id, **values(line)))
            changes = True
    if not changes:
        return PersistResult(remarks=f"GR {doc.gr_number}: no changes", entity={"gr_id": str(existing.gr_id)})
    existing.version += 1
    existing.source_record_id = ctx.record_id
    await s.flush()
    after = {**repo.snapshot(existing), "lines": [repo.snapshot(l) for l in await repo.gr_lines(s, existing.gr_id)]}
    ctx.audit("GR_UPDATED", before=before, after=after)
    status = await _recompute_po_status(ctx, po)
    return PersistResult(remarks=f"GR {doc.gr_number} updated, version {existing.version}" +
                         (f"; PO now {status}" if status else ""), entity={"gr_id": str(existing.gr_id)})


INTERNAL_HANDLERS = {
    "SUPPLIER": supplier, "SUPPLIER_CONTACT": supplier_contact, "ITEM": item, "UOM_CONVERSION": uom_conversion,
    "MATCHING_RULE": matching_rule, "USER": user, "CONTRACT": contract, "CONTRACT_AMENDMENT": contract_amendment,
    "PO": purchase_order, "GR": goods_receipt,
}


# =============================================================================
# EXTERNAL document types
# =============================================================================


async def _near_duplicate_params(ctx: Ctx) -> tuple[Decimal, int, str]:
    rule = await repo.active_rule(ctx.session, "NEAR_DUPLICATE_INVOICE")
    params = (rule.rule_parameters if rule else {}) or {}
    version = f"NEAR_DUPLICATE_INVOICE v{rule.version}" if rule else "built-in default"
    return Decimal(str(params.get("total_pct", 1))), int(params.get("days", 30)), version


async def invoice(ctx: Ctx, doc: d.InvoiceDoc) -> PersistResult:
    s = ctx.session
    signals: list[SignalSpec] = []
    notes: list[str] = []
    normalized = normalize_invoice_number(doc.invoice_number)

    # --- supplier: by code, then by tax ID; never created here
    sup = None
    if doc.supplier_code:
        sup = await repo.supplier_by_code(s, doc.supplier_code)
    if sup is None and doc.supplier_tax_id:
        sup = await repo.supplier_by_tax_id(s, doc.supplier_tax_id)
        if sup is not None:
            notes.append(f"supplier matched by tax ID ({sup.supplier_code})")
    if sup is None:
        if doc.supplier_code and await records_repo.pending_internal_with(s, "supplier_code", doc.supplier_code, "SUPPLIER"):
            raise DependencyMissing(f"supplier {doc.supplier_code} (still being loaded from the ERP feed)",
                                    "SUPPLIER", "supplier_code", doc.supplier_code)
        signals.append(SignalSpec(
            "NEW_SUPPLIER_DETAILS", "HIGH",
            f"Invoice from '{doc.supplier_name}' does not match any supplier in the master "
            f"(code {doc.supplier_code or 'not given'}, tax ID {doc.supplier_tax_id or 'not given'}).",
            "invoice_unknown_supplier",
            evidence={"supplier_name": doc.supplier_name, "supplier_code": doc.supplier_code,
                      "tax_id": doc.supplier_tax_id}))

    # --- PO: may legitimately be missing (that is an exception for Phase 2)
    po = None
    if doc.po_number:
        po = await repo.po_by_number(s, doc.po_number)
        if po is None:
            if await records_repo.pending_internal_with(s, "po_number", doc.po_number, "PO"):
                raise DependencyMissing(f"PO {doc.po_number} (still being loaded from the ERP feed)",
                                        "PO", "po_number", doc.po_number)
            notes.append(f"PO {doc.po_number} not found")
        elif sup is not None and po.supplier_id != sup.supplier_id:
            notes.append(f"PO {doc.po_number} belongs to a different supplier")
    else:
        notes.append("no PO number on invoice")

    # --- exact duplicate: same master supplier + normalised number
    if sup is not None and not ctx.overrides.get("duplicate_cleared"):
        dups = await repo.invoices_by_normalized(s, sup.supplier_id, normalized)
        if dups:
            evidence = [{"invoice_id": str(i.invoice_id), "invoice_number": i.invoice_number,
                         "invoice_date": i.invoice_date.isoformat(), "total_amount": str(i.total_amount),
                         "status": i.status} for i in dups]
            return _hold(
                "POSSIBLE_DUPLICATE",
                f"Invoice {doc.invoice_number} from {sup.supplier_code} matches {len(dups)} earlier invoice(s) "
                f"after normalisation ({normalized}). Not stored until a person decides.",
                {"normalized_number": normalized, "matches": evidence,
                 "incoming": {"invoice_number": doc.invoice_number, "invoice_date": doc.invoice_date.isoformat(),
                              "total_amount": str(doc.total_amount), "currency": doc.currency}},
                signals + [SignalSpec("POSSIBLE_DUPLICATE_INVOICE", "HIGH",
                                      f"Same supplier and invoice number ({normalized}) as an earlier invoice.",
                                      "invoice_exact_duplicate", supplier_id=sup.supplier_id,
                                      evidence={"matches": evidence})],
            )

    # --- corrected invoice: link only; a person confirms the supersede (Phase 2)
    original_id = None
    if doc.original_invoice_number and sup is not None:
        originals = await repo.invoices_by_normalized(s, sup.supplier_id,
                                                      normalize_invoice_number(doc.original_invoice_number))
        if originals:
            original_id = originals[0].invoice_id
            notes.append(f"corrects invoice {originals[0].invoice_number}; supersede awaits human confirmation")
        else:
            notes.append(f"original invoice {doc.original_invoice_number} not found")

    inv = repo.add(s, repo.Invoice(
        invoice_number=doc.invoice_number, invoice_number_normalized=normalized, reported_po_number=doc.po_number,
        po_id=po.po_id if po else None, supplier_id=sup.supplier_id if sup else None,
        reported_supplier_code=doc.supplier_code, reported_supplier_name=doc.supplier_name,
        reported_tax_id=doc.supplier_tax_id, reported_bank_account=doc.bank_account,
        reported_ifsc_code=doc.ifsc_code, reported_contact_email=doc.contact_email,
        invoice_date=doc.invoice_date, currency=doc.currency, subtotal=doc.subtotal,
        freight_amount=doc.freight_amount, tax_amount=doc.tax_amount, total_amount=doc.total_amount,
        payment_terms_days=doc.payment_terms_days, original_invoice_id=original_id,
        status="RECEIVED", processing_status="PENDING", source_record_id=ctx.record_id, version=1,
    ))
    await s.flush()
    po_lines = {l.line_number: l for l in await repo.po_lines(s, po.po_id)} if po else {}
    for line in doc.lines:
        pl = po_lines.get(line.po_line_number) if line.po_line_number else None
        repo.add(s, repo.InvoiceLine(
            invoice_id=inv.invoice_id, line_number=line.line_number, po_line_id=pl.po_line_id if pl else None,
            reported_po_line_number=line.po_line_number, reported_sku=line.sku,
            reported_description=line.description, quantity=line.quantity, uom=line.uom,
            unit_price=line.unit_price, tax_rate=line.tax_rate, line_amount=line.line_amount))
    await s.flush()
    ctx.audit("INVOICE_CREATED", after={**repo.snapshot(inv), "lines": len(doc.lines)},
              invoice_id=inv.invoice_id, details={"notes": notes})

    # --- advisory checks against the supplier master
    if sup is not None:
        mism = {}
        if doc.bank_account and doc.bank_account != sup.bank_account:
            mism["bank_account"] = {"invoice": detectors.mask_account(doc.bank_account),
                                    "master": detectors.mask_account(sup.bank_account)}
        if doc.ifsc_code and doc.ifsc_code != sup.ifsc_code:
            mism["ifsc_code"] = {"invoice": doc.ifsc_code, "master": sup.ifsc_code}
        if mism:
            signals.append(SignalSpec(
                "BANK_MISMATCH_VS_MASTER", "HIGH",
                f"Bank details on the invoice differ from the supplier master ({', '.join(mism)}). "
                f"Payment must use the master details; only the supplier master team can change them.",
                "invoice_bank_vs_master", invoice_id=inv.invoice_id, supplier_id=sup.supplier_id, evidence=mism))
        if doc.supplier_tax_id and doc.supplier_tax_id != sup.tax_id.upper():
            signals.append(SignalSpec(
                "NEW_SUPPLIER_DETAILS", "MEDIUM", "Tax ID on the invoice differs from the supplier master.",
                "invoice_tax_vs_master", invoice_id=inv.invoice_id, supplier_id=sup.supplier_id,
                evidence={"invoice": doc.supplier_tax_id, "master": sup.tax_id}))
        if doc.contact_email:
            domain = email_domain(doc.contact_email)
            known = {email_domain(c.email) for c in await repo.contacts_for(s, sup.supplier_id)}
            if known and domain not in known:
                imitated = detectors.lookalike_of(domain, known)
                signals.append(SignalSpec(
                    "SENDER_DOMAIN_MISMATCH", "HIGH" if imitated else "MEDIUM",
                    f"Invoice contact domain {domain} is not one of the supplier's known domains"
                    + (f" and imitates {imitated}." if imitated else "."),
                    "invoice_contact_domain", invoice_id=inv.invoice_id, supplier_id=sup.supplier_id,
                    evidence={"domain": domain, "known_domains": sorted(known), "imitates": imitated}))

        total_pct, days, rule_version = await _near_duplicate_params(ctx)
        near = await repo.near_duplicate_invoices(s, sup.supplier_id, normalized, doc.total_amount,
                                                  doc.invoice_date, total_pct, days)
        near = [n for n in near if n.invoice_id != inv.invoice_id]
        if near:
            signals.append(SignalSpec(
                "POSSIBLE_DUPLICATE_INVOICE", "MEDIUM",
                f"Different invoice number but same supplier, total within {total_pct}% and date within {days} days "
                f"of {len(near)} earlier invoice(s). Not held.",
                "invoice_near_duplicate", invoice_id=inv.invoice_id, supplier_id=sup.supplier_id,
                evidence={"rule": rule_version, "matches": [
                    {"invoice_id": str(n.invoice_id), "invoice_number": n.invoice_number,
                     "total_amount": str(n.total_amount), "invoice_date": n.invoice_date.isoformat()} for n in near]}))

    for spec in signals:
        spec.invoice_id = spec.invoice_id or inv.invoice_id
    remarks = f"Invoice {doc.invoice_number} stored ({len(doc.lines)} lines)"
    if notes:
        remarks += "; " + "; ".join(notes)
    return PersistResult(remarks=remarks, signals=signals, invoice_id=inv.invoice_id,
                         entity={"invoice_id": str(inv.invoice_id)})


async def email(ctx: Ctx, doc: d.EmailDoc) -> PersistResult:
    s = ctx.session
    if await repo.email_by_message_id(s, doc.message_id):
        raise DataError(f"An email with message_id {doc.message_id} already exists with different content")
    sender = doc.sender
    domain = email_domain(sender)
    verified_contact = await repo.verified_contact_by_email(s, sender)
    internal_user = await repo.active_user_by_email(s, sender)
    is_internal = internal_user is not None or domain == settings.internal_email_domain
    sender_verified = verified_contact is not None or internal_user is not None

    em = repo.add(s, repo.Email(
        message_id=doc.message_id, thread_id=doc.thread_id, sender_email=sender, recipient_email=doc.recipient,
        subject=doc.subject, body=doc.body, received_at=doc.received_at, sender_verified=sender_verified,
        processing_status="PENDING", source_record_id=ctx.record_id))
    await s.flush()

    text = f"{doc.subject or ''}\n{doc.body}"
    refs = []
    referenced_suppliers: set[UUID] = set()
    for po_no in detectors.find_po_numbers(text):
        po = await repo.po_by_number(s, po_no)
        if po:
            in_subject = po_no.lower() in (doc.subject or "").lower()
            refs.append(repo.EmailReference(email_id=em.email_id, po_id=po.po_id,
                                            relevance_score=Decimal("0.90") if in_subject else Decimal("0.75"),
                                            matching_reason=f"PO number {po_no} found in {'subject' if in_subject else 'body'}"))
            referenced_suppliers.add(po.supplier_id)
    for gr_no in detectors.find_gr_numbers(text):
        gr = await repo.gr_by_number(s, gr_no)
        if gr:
            refs.append(repo.EmailReference(email_id=em.email_id, gr_id=gr.gr_id, relevance_score=Decimal("0.75"),
                                            matching_reason=f"GR number {gr_no} found in email text"))
    for inv_norm in detectors.find_invoice_numbers(text):
        for inv in await repo.invoice_by_normalized_any(s, inv_norm):
            refs.append(repo.EmailReference(email_id=em.email_id, invoice_id=inv.invoice_id,
                                            relevance_score=Decimal("0.70"),
                                            matching_reason=f"Invoice number {inv.invoice_number} found in email text"))
            if inv.supplier_id:
                referenced_suppliers.add(inv.supplier_id)
    for r in refs:
        s.add(r)
    await s.flush()
    ctx.audit("EMAIL_CREATED", after={**repo.snapshot(em, exclude={"body"}), "body_chars": len(doc.body)},
              details={"references": [r.matching_reason for r in refs], "sender_verified": sender_verified})

    signals: list[SignalSpec] = []
    known = await repo.all_contact_domains(s)
    imitated = detectors.lookalike_of(domain, set(known)) if not is_internal else None
    if imitated:
        signals.append(SignalSpec(
            "SENDER_DOMAIN_MISMATCH", "HIGH", f"Sender domain {domain} imitates known supplier domain {imitated}.",
            "email_lookalike_domain", email_id=em.email_id, evidence={"domain": domain, "imitates": imitated}))
    elif referenced_suppliers and not is_internal:
        expected = {dom for dom, sids in known.items() if sids & referenced_suppliers}
        if expected and domain not in expected:
            signals.append(SignalSpec(
                "SENDER_DOMAIN_MISMATCH", "MEDIUM",
                f"Email refers to records of a supplier whose known domains are {', '.join(sorted(expected))}, "
                f"but was sent from {domain}.",
                "email_domain_vs_referenced_supplier", email_id=em.email_id,
                evidence={"domain": domain, "expected_domains": sorted(expected)}))
    if not sender_verified and not is_internal:
        signals.append(SignalSpec(
            "UNVERIFIED_SENDER", "MEDIUM", f"Sender {sender} is not a verified supplier contact or Orvane user.",
            "email_unverified_sender", email_id=em.email_id, evidence={"sender": sender}))
    bank = detectors.bank_change_match(text)
    if bank and not is_internal:
        signals.append(SignalSpec(
            "BANK_DETAILS_CHANGE_REQUEST", "HIGH",
            "Email appears to request a change of bank details. Only the supplier master team can change them, "
            "after calling a contact already on file. Do not act on this email.",
            "email_bank_change_regex", email_id=em.email_id, evidence={"matched_text": bank}))
    urgent = detectors.urgency_match(text)
    if urgent and not is_internal:
        signals.append(SignalSpec(
            "URGENCY_PRESSURE", "MEDIUM" if bank else "LOW",
            "Email uses urgency or pressure language" + (" together with a bank-detail change." if bank else "."),
            "email_urgency_regex", email_id=em.email_id, evidence={"matched_text": urgent}))

    return PersistResult(
        remarks=f"Email stored; {len(refs)} link(s) suggested" + ("" if refs else " (no business references found)"),
        signals=signals, entity={"email_id": str(em.email_id), "references": len(refs)})


async def external_master_data(ctx: Ctx, doc_type: str, doc: Any) -> PersistResult:
    """Master data or amendments arriving on the public channel: stored as evidence, held."""
    s = ctx.session
    requested = doc.model_dump(mode="json", exclude={"document_type"}, by_alias=True) if doc is not None else None
    current = None
    supplier_id = None
    code = getattr(doc, "supplier_code", None)
    if code:
        sup = await repo.supplier_by_code(s, code)
        if sup is not None:
            supplier_id = sup.supplier_id
            current = repo.snapshot(sup)
    changed = sorted(k for k in (requested or {}) if current is not None and k in current
                     and str(current[k]) != str(requested[k]))
    severity = "HIGH" if doc_type in ("SUPPLIER", "SUPPLIER_CONTACT") else "MEDIUM"
    return _hold(
        "EXTERNAL_MASTER_DATA",
        f"{doc_type} data arrived on the external channel. Master data can only change through the ERP feed with "
        f"approval; stored as evidence only.",
        {"document_type": doc_type, "requested": requested, "current": current, "changed_fields": changed},
        [SignalSpec("MASTER_DATA_CHANGE_REQUEST", severity,
                    f"External submission of {doc_type} data" + (f" changing {', '.join(changed)}" if changed else "") + ".",
                    "external_master_data", supplier_id=supplier_id,
                    evidence={"document_type": doc_type, "changed_fields": changed})],
    )


EXTERNAL_HANDLERS = {"INVOICE": invoice, "EMAIL": email}
