"""SQLAlchemy ORM models. They mirror db/init.sql plus db/migrations.

Only the tables the app touches are mapped. The schema itself is owned by the SQL
files, not by these models (no create_all).
"""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Boolean, Date, ForeignKey, Integer, Numeric, SmallInteger, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

TSTZ = TIMESTAMP(timezone=True)


def _pk() -> Mapped[UUID]:
    return mapped_column(PG_UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())


def _fk(target: str, nullable: bool = False) -> Mapped:
    return mapped_column(PG_UUID(as_uuid=True), ForeignKey(target), nullable=nullable)


class IncomingRecord(Base):
    __tablename__ = "incoming_records"
    record_id: Mapped[UUID] = _pk()
    raw_payload: Mapped[dict] = mapped_column(JSONB)
    record_type: Mapped[str] = mapped_column(String(30), default="UNKNOWN")
    guardrail_status: Mapped[str] = mapped_column(String(20), default="PENDING")
    processing_status: Mapped[str] = mapped_column(String(30), default="PENDING")
    processing_remarks: Mapped[str | None] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    ingested_at: Mapped[datetime] = mapped_column(TSTZ, server_default=func.now())
    processed_at: Mapped[datetime | None] = mapped_column(TSTZ)
    # migration 001
    batch_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    source_filename: Mapped[str | None] = mapped_column(String(255))
    source_channel: Mapped[str] = mapped_column(String(10))
    trace_id: Mapped[str | None] = mapped_column(String(100))
    priority: Mapped[int] = mapped_column(SmallInteger, default=50)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(TSTZ)
    guardrail_details: Mapped[dict | None] = mapped_column(JSONB)
    classification_details: Mapped[dict | None] = mapped_column(JSONB)
    review_reason: Mapped[str | None] = mapped_column(String(50))
    review_details: Mapped[dict | None] = mapped_column(JSONB)
    risk_level: Mapped[str] = mapped_column(String(10), default="NONE")
    updated_at: Mapped[datetime] = mapped_column(TSTZ, server_default=func.now())


class User(Base):
    __tablename__ = "users"
    user_id: Mapped[UUID] = _pk()
    name: Mapped[str] = mapped_column(String(150))
    email: Mapped[str] = mapped_column(String(255), unique=True)
    role: Mapped[str] = mapped_column(String(30))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Item(Base):
    __tablename__ = "items"
    item_id: Mapped[UUID] = _pk()
    sku: Mapped[str] = mapped_column(String(50), unique=True)
    item_name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    base_uom: Mapped[str] = mapped_column(String(20))


class Supplier(Base):
    __tablename__ = "suppliers"
    supplier_id: Mapped[UUID] = _pk()
    supplier_code: Mapped[str] = mapped_column(String(50), unique=True)
    supplier_name: Mapped[str] = mapped_column(String(255))
    tax_id: Mapped[str] = mapped_column(String(50))
    bank_account: Mapped[str] = mapped_column(String(50))
    ifsc_code: Mapped[str] = mapped_column(String(20))
    beneficiary_name: Mapped[str] = mapped_column(String(255))
    payment_terms_days: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20))
    version: Mapped[int] = mapped_column(Integer, default=1)


class SupplierContact(Base):
    __tablename__ = "supplier_contacts"
    contact_id: Mapped[UUID] = _pk()
    supplier_id: Mapped[UUID] = _fk("suppliers.supplier_id")
    contact_name: Mapped[str] = mapped_column(String(150))
    email: Mapped[str] = mapped_column(String(255))
    phone: Mapped[str | None] = mapped_column(String(30))
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    version: Mapped[int] = mapped_column(Integer, default=1)


class UomConversion(Base):
    __tablename__ = "uom_conversions"
    conversion_id: Mapped[UUID] = _pk()
    item_id: Mapped[UUID] = _fk("items.item_id")
    from_uom: Mapped[str] = mapped_column(String(20))
    to_uom: Mapped[str] = mapped_column(String(20))
    conversion_factor: Mapped[Decimal] = mapped_column(Numeric(18, 6))


class Contract(Base):
    __tablename__ = "contracts"
    contract_id: Mapped[UUID] = _pk()
    contract_number: Mapped[str] = mapped_column(String(50), unique=True)
    supplier_id: Mapped[UUID] = _fk("suppliers.supplier_id")
    effective_from: Mapped[date] = mapped_column(Date)
    effective_to: Mapped[date] = mapped_column(Date)
    currency: Mapped[str] = mapped_column(String(3))
    minimum_order_value: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    payment_terms_days: Mapped[int] = mapped_column(Integer)
    terms_and_conditions: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20))
    source_record_id: Mapped[UUID] = _fk("incoming_records.record_id")
    version: Mapped[int] = mapped_column(Integer, default=1)


class ContractLine(Base):
    __tablename__ = "contract_lines"
    contract_line_id: Mapped[UUID] = _pk()
    contract_id: Mapped[UUID] = _fk("contracts.contract_id")
    item_id: Mapped[UUID] = _fk("items.item_id")
    agreed_unit_price: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    uom: Mapped[str] = mapped_column(String(20))
    minimum_order_quantity: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    order_multiple: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    payment_terms_days: Mapped[int | None] = mapped_column(Integer)


class ContractAmendment(Base):
    __tablename__ = "contract_amendments"
    amendment_id: Mapped[UUID] = _pk()
    contract_line_id: Mapped[UUID] = _fk("contract_lines.contract_line_id")
    revised_unit_price: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    effective_from: Mapped[date] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)
    reason: Mapped[str] = mapped_column(Text)
    approved_by: Mapped[UUID] = _fk("users.user_id")
    approved_at: Mapped[datetime] = mapped_column(TSTZ)
    status: Mapped[str] = mapped_column(String(20))
    source_record_id: Mapped[UUID] = _fk("incoming_records.record_id")


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"
    po_id: Mapped[UUID] = _pk()
    po_number: Mapped[str] = mapped_column(String(50), unique=True)
    supplier_id: Mapped[UUID] = _fk("suppliers.supplier_id")
    buyer_email: Mapped[str] = mapped_column(String(255))
    order_date: Mapped[date] = mapped_column(Date)
    currency: Mapped[str] = mapped_column(String(3))
    freight_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    payment_terms_days: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(30))
    processing_status: Mapped[str] = mapped_column(String(30), default="PENDING")
    source_record_id: Mapped[UUID] = _fk("incoming_records.record_id")
    version: Mapped[int] = mapped_column(Integer, default=1)


class PurchaseOrderLine(Base):
    __tablename__ = "purchase_order_lines"
    po_line_id: Mapped[UUID] = _pk()
    po_id: Mapped[UUID] = _fk("purchase_orders.po_id")
    line_number: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[UUID] = _fk("items.item_id")
    contract_line_id: Mapped[UUID | None] = _fk("contract_lines.contract_line_id", nullable=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    uom: Mapped[str] = mapped_column(String(20))
    unit_price: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    tax_rate: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=0)
    line_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    payment_terms_days: Mapped[int | None] = mapped_column(Integer)


class GoodsReceipt(Base):
    __tablename__ = "goods_receipts"
    gr_id: Mapped[UUID] = _pk()
    gr_number: Mapped[str] = mapped_column(String(50), unique=True)
    po_id: Mapped[UUID] = _fk("purchase_orders.po_id")
    receipt_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(30))
    processing_status: Mapped[str] = mapped_column(String(30), default="PENDING")
    source_record_id: Mapped[UUID] = _fk("incoming_records.record_id")
    version: Mapped[int] = mapped_column(Integer, default=1)


class GoodsReceiptLine(Base):
    __tablename__ = "goods_receipt_lines"
    gr_line_id: Mapped[UUID] = _pk()
    gr_id: Mapped[UUID] = _fk("goods_receipts.gr_id")
    po_line_id: Mapped[UUID] = _fk("purchase_order_lines.po_line_id")
    received_quantity: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    rejected_quantity: Mapped[Decimal] = mapped_column(Numeric(18, 6), default=0)
    returned_quantity: Mapped[Decimal] = mapped_column(Numeric(18, 6), default=0)
    uom: Mapped[str] = mapped_column(String(20))


class Invoice(Base):
    __tablename__ = "invoices"
    invoice_id: Mapped[UUID] = _pk()
    invoice_number: Mapped[str] = mapped_column(String(100))
    invoice_number_normalized: Mapped[str | None] = mapped_column(String(100))
    reported_po_number: Mapped[str | None] = mapped_column(String(50))
    po_id: Mapped[UUID | None] = _fk("purchase_orders.po_id", nullable=True)
    supplier_id: Mapped[UUID | None] = _fk("suppliers.supplier_id", nullable=True)
    reported_supplier_code: Mapped[str | None] = mapped_column(String(50))
    reported_supplier_name: Mapped[str] = mapped_column(String(255))
    reported_tax_id: Mapped[str | None] = mapped_column(String(50))
    reported_bank_account: Mapped[str | None] = mapped_column(String(50))
    reported_ifsc_code: Mapped[str | None] = mapped_column(String(20))
    reported_contact_email: Mapped[str | None] = mapped_column(String(255))
    invoice_date: Mapped[date] = mapped_column(Date)
    currency: Mapped[str] = mapped_column(String(3))
    subtotal: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    freight_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0)
    tax_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    payment_terms_days: Mapped[int] = mapped_column(Integer)
    original_invoice_id: Mapped[UUID | None] = _fk("invoices.invoice_id", nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="RECEIVED")
    processing_status: Mapped[str] = mapped_column(String(30), default="PENDING")
    source_record_id: Mapped[UUID] = _fk("incoming_records.record_id")
    version: Mapped[int] = mapped_column(Integer, default=1)
    # migration 002
    match_status: Mapped[str | None] = mapped_column(String(30))
    match_result: Mapped[dict | None] = mapped_column(JSONB)
    matched_at: Mapped[datetime | None] = mapped_column(TSTZ)
    approved_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    hold_reason: Mapped[str | None] = mapped_column(Text)
    routed_to: Mapped[str | None] = mapped_column(String(30))
    agent_note: Mapped[str | None] = mapped_column(Text)
    trace_id: Mapped[str | None] = mapped_column(String(100))
    process_attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(TSTZ, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(TSTZ, server_default=func.now())


class InvoiceLine(Base):
    __tablename__ = "invoice_lines"
    invoice_line_id: Mapped[UUID] = _pk()
    invoice_id: Mapped[UUID] = _fk("invoices.invoice_id")
    line_number: Mapped[int] = mapped_column(Integer)
    po_line_id: Mapped[UUID | None] = _fk("purchase_order_lines.po_line_id", nullable=True)
    reported_po_line_number: Mapped[int | None] = mapped_column(Integer)
    reported_sku: Mapped[str | None] = mapped_column(String(50))
    reported_description: Mapped[str | None] = mapped_column(Text)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    uom: Mapped[str] = mapped_column(String(20))
    unit_price: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    tax_rate: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=0)
    line_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))


class MatchingRule(Base):
    __tablename__ = "matching_rules"
    rule_id: Mapped[UUID] = _pk()
    rule_code: Mapped[str] = mapped_column(String(50))
    rule_description: Mapped[str] = mapped_column(Text)
    rule_parameters: Mapped[dict] = mapped_column(JSONB, default=dict)
    effective_from: Mapped[date] = mapped_column(Date)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    version: Mapped[int] = mapped_column(Integer, default=1)


class Email(Base):
    __tablename__ = "emails"
    email_id: Mapped[UUID] = _pk()
    message_id: Mapped[str] = mapped_column(String(255), unique=True)
    thread_id: Mapped[str | None] = mapped_column(String(255))
    sender_email: Mapped[str] = mapped_column(String(255))
    recipient_email: Mapped[str] = mapped_column(String(255))
    subject: Mapped[str | None] = mapped_column(String(500))
    body: Mapped[str | None] = mapped_column(Text)
    received_at: Mapped[datetime] = mapped_column(TSTZ)
    sender_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    processing_status: Mapped[str] = mapped_column(String(30), default="PENDING")
    source_record_id: Mapped[UUID | None] = _fk("incoming_records.record_id", nullable=True)
    # migration 002
    direction: Mapped[str] = mapped_column(String(10), default="INBOUND")
    invoice_id: Mapped[UUID | None] = _fk("invoices.invoice_id", nullable=True)
    decision_id: Mapped[UUID | None] = _fk("agent_decisions.decision_id", nullable=True)
    sent_by: Mapped[str | None] = mapped_column(String(150))


class EmailReference(Base):
    __tablename__ = "email_references"
    reference_id: Mapped[UUID] = _pk()
    email_id: Mapped[UUID] = _fk("emails.email_id")
    invoice_id: Mapped[UUID | None] = _fk("invoices.invoice_id", nullable=True)
    po_id: Mapped[UUID | None] = _fk("purchase_orders.po_id", nullable=True)
    gr_id: Mapped[UUID | None] = _fk("goods_receipts.gr_id", nullable=True)
    relevance_score: Mapped[Decimal] = mapped_column(Numeric(5, 4))
    matching_reason: Mapped[str] = mapped_column(Text)
    confirmation_status: Mapped[str] = mapped_column(String(20), default="SUGGESTED")


class AuditLog(Base):
    __tablename__ = "audit_logs"
    audit_id: Mapped[UUID] = _pk()
    record_id: Mapped[UUID | None] = _fk("incoming_records.record_id", nullable=True)
    invoice_id: Mapped[UUID | None] = _fk("invoices.invoice_id", nullable=True)
    decision_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    approval_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    actor_type: Mapped[str] = mapped_column(String(20))
    actor_id: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(100))
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    before_value: Mapped[dict | None] = mapped_column(JSONB)
    after_value: Mapped[dict | None] = mapped_column(JSONB)
    trace_id: Mapped[str | None] = mapped_column(String(100))
    idempotency_key: Mapped[str | None] = mapped_column(String(100), unique=True)
    created_at: Mapped[datetime] = mapped_column(TSTZ, server_default=func.clock_timestamp())
    retain_until: Mapped[datetime] = mapped_column(TSTZ)


class RiskSignal(Base):
    __tablename__ = "risk_signals"
    signal_id: Mapped[UUID] = _pk()
    record_id: Mapped[UUID] = _fk("incoming_records.record_id")
    invoice_id: Mapped[UUID | None] = _fk("invoices.invoice_id", nullable=True)
    email_id: Mapped[UUID | None] = _fk("emails.email_id", nullable=True)
    supplier_id: Mapped[UUID | None] = _fk("suppliers.supplier_id", nullable=True)
    signal_code: Mapped[str] = mapped_column(String(50))
    severity: Mapped[str] = mapped_column(String(10))
    source: Mapped[str] = mapped_column(String(10))
    detector: Mapped[str] = mapped_column(String(100))
    evidence: Mapped[dict] = mapped_column(JSONB, default=dict)
    explanation: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="OPEN")
    reviewed_by: Mapped[str | None] = mapped_column(String(150))
    review_note: Mapped[str | None] = mapped_column(Text)
    reviewed_at: Mapped[datetime | None] = mapped_column(TSTZ)
    trace_id: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(TSTZ, server_default=func.now())


class InvoiceException(Base):
    __tablename__ = "invoice_exceptions"
    exception_id: Mapped[UUID] = _pk()
    invoice_id: Mapped[UUID] = _fk("invoices.invoice_id")
    invoice_line_id: Mapped[UUID | None] = _fk("invoice_lines.invoice_line_id", nullable=True)
    rule_id: Mapped[UUID | None] = _fk("matching_rules.rule_id", nullable=True)
    exception_type: Mapped[str] = mapped_column(String(50))
    expected_value: Mapped[dict] = mapped_column(JSONB)
    actual_value: Mapped[dict] = mapped_column(JSONB)
    variance_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    status: Mapped[str] = mapped_column(String(30), default="OPEN")
    detected_at: Mapped[datetime] = mapped_column(TSTZ, server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(TSTZ)
    check_code: Mapped[str | None] = mapped_column(String(50))
    message: Mapped[str | None] = mapped_column(Text)


class AgentDecision(Base):
    __tablename__ = "agent_decisions"
    decision_id: Mapped[UUID] = _pk()
    invoice_id: Mapped[UUID] = _fk("invoices.invoice_id")
    recommended_action: Mapped[str] = mapped_column(String(50))
    reasoning: Mapped[str] = mapped_column(Text)
    evidence_snapshot: Mapped[dict] = mapped_column(JSONB, default=dict)
    proposed_changes: Mapped[dict] = mapped_column(JSONB, default=dict)
    proposed_payable_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    confidence_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    draft_email: Mapped[str | None] = mapped_column(Text)
    record_versions: Mapped[dict] = mapped_column(JSONB, default=dict)
    requires_approval: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(30), default="PENDING")
    trace_id: Mapped[str | None] = mapped_column(String(100))
    model_name: Mapped[str | None] = mapped_column(String(100))
    prompt_version: Mapped[str | None] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(TSTZ, server_default=func.now())
    # migration 002
    decided_by: Mapped[str] = mapped_column(String(10), default="AGENT")
    review_label: Mapped[str | None] = mapped_column(String(30))
    amount_basis: Mapped[str | None] = mapped_column(String(40))
    validation: Mapped[dict] = mapped_column(JSONB, default=dict)
    payload_hash: Mapped[str | None] = mapped_column(String(64))
    match_fingerprint: Mapped[str | None] = mapped_column(String(64))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    tool_calls: Mapped[int | None] = mapped_column(Integer)


class Approval(Base):
    __tablename__ = "approvals"
    approval_id: Mapped[UUID] = _pk()
    decision_id: Mapped[UUID] = _fk("agent_decisions.decision_id")
    approver_id: Mapped[UUID | None] = _fk("users.user_id", nullable=True)
    approver_name: Mapped[str | None] = mapped_column(String(150))
    decision: Mapped[str] = mapped_column(String(20))
    comments: Mapped[str | None] = mapped_column(Text)
    approved_payload_hash: Mapped[str] = mapped_column(String(64))
    verification_details: Mapped[dict | None] = mapped_column(JSONB)
    decided_at: Mapped[datetime] = mapped_column(TSTZ, server_default=func.now())


class InvoiceReceiptAllocation(Base):
    __tablename__ = "invoice_receipt_allocations"
    allocation_id: Mapped[UUID] = _pk()
    invoice_line_id: Mapped[UUID] = _fk("invoice_lines.invoice_line_id")
    gr_line_id: Mapped[UUID] = _fk("goods_receipt_lines.gr_line_id")
    allocated_base_quantity: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    status: Mapped[str] = mapped_column(String(20))
    approval_id: Mapped[UUID] = _fk("approvals.approval_id")
    created_at: Mapped[datetime] = mapped_column(TSTZ, server_default=func.now())


class InvoiceAction(Base):
    __tablename__ = "invoice_actions"
    action_id: Mapped[UUID] = _pk()
    invoice_id: Mapped[UUID] = _fk("invoices.invoice_id")
    decision_id: Mapped[UUID | None] = _fk("agent_decisions.decision_id", nullable=True)
    action: Mapped[str] = mapped_column(String(30))
    actor_name: Mapped[str] = mapped_column(String(150))
    note: Mapped[str] = mapped_column(Text)
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(TSTZ, server_default=func.now())


__all__ = [
    "InvoiceException", "AgentDecision", "Approval", "InvoiceReceiptAllocation", "InvoiceAction",
    "IncomingRecord", "User", "Item", "Supplier", "SupplierContact", "UomConversion",
    "Contract", "ContractLine", "ContractAmendment", "PurchaseOrder", "PurchaseOrderLine",
    "GoodsReceipt", "GoodsReceiptLine", "Invoice", "InvoiceLine", "MatchingRule",
    "Email", "EmailReference", "AuditLog", "RiskSignal",
]
