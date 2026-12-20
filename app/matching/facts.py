"""Plain facts the match engine works on. The loader fills them from the database;
tests build them by hand. No ORM objects and no I/O here."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from uuid import UUID


@dataclass
class InvoiceLineFacts:
    invoice_line_id: UUID
    line_number: int
    po_line_id: UUID | None
    reported_po_line_number: int | None
    sku: str | None
    description: str | None
    quantity: Decimal
    uom: str
    unit_price: Decimal
    tax_rate: Decimal
    line_amount: Decimal


@dataclass
class InvoiceFacts:
    invoice_id: UUID
    invoice_number: str
    invoice_date: date
    currency: str
    subtotal: Decimal
    freight_amount: Decimal
    tax_amount: Decimal
    total_amount: Decimal
    payment_terms_days: int
    status: str
    supplier_id: UUID | None
    reported_supplier_code: str | None
    reported_supplier_name: str
    reported_tax_id: str | None
    reported_bank_account: str | None
    reported_ifsc_code: str | None
    po_id: UUID | None
    reported_po_number: str | None
    original_invoice_id: UUID | None
    lines: list[InvoiceLineFacts] = field(default_factory=list)


@dataclass
class SupplierFacts:
    supplier_id: UUID
    supplier_code: str
    supplier_name: str
    status: str
    tax_id: str
    bank_account: str
    ifsc_code: str


@dataclass
class POLineFacts:
    po_line_id: UUID
    line_number: int
    item_id: UUID
    sku: str
    base_uom: str
    quantity: Decimal
    uom: str
    unit_price: Decimal
    tax_rate: Decimal
    contract_line_id: UUID | None


@dataclass
class POFacts:
    po_id: UUID
    po_number: str
    supplier_id: UUID
    buyer_email: str
    order_date: date
    currency: str
    freight_amount: Decimal
    payment_terms_days: int
    status: str
    lines: dict[UUID, POLineFacts] = field(default_factory=dict)


@dataclass
class ReceiptLineFacts:
    gr_line_id: UUID
    gr_number: str
    receipt_date: date
    status: str
    po_line_id: UUID
    net_quantity: Decimal      # received - rejected - returned, in `uom`
    uom: str


@dataclass
class AmendmentFacts:
    amendment_id: UUID
    contract_line_id: UUID
    contract_number: str
    revised_unit_price: Decimal
    uom: str                   # the contract line's unit
    effective_from: date
    effective_to: date | None
    status: str
    approved_by: str           # approver's email
    reason: str


@dataclass
class SignalFacts:
    signal_id: UUID
    code: str
    severity: str
    explanation: str


@dataclass
class OriginalInvoiceFacts:
    invoice_id: UUID
    invoice_number: str
    status: str


@dataclass
class Snapshot:
    invoice: InvoiceFacts
    supplier: SupplierFacts | None
    po: POFacts | None
    receipts: list[ReceiptLineFacts]
    allocated_base: dict[UUID, Decimal]                 # po_line_id -> base qty already approved on other invoices
    amendments: list[AmendmentFacts]
    factors: dict[tuple[UUID, str], Decimal | None]     # (item_id, uom) -> multiply to get the item's base unit
    rules: dict[str, dict]                              # active matching rules: code -> {"params", "version", "rule_id"}
    signals: list[SignalFacts]
    original: OriginalInvoiceFacts | None
    today: date
    versions: dict = field(default_factory=dict)        # record versions, for the audit trail
