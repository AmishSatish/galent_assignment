"""Document-type models: the JSON format both intake channels accept.

The same models are used in two ways:
  * INTERNAL channel: strict. `document_type` is required and unknown keys are errors.
  * EXTERNAL channel: lenient matching. Unknown keys are pruned (and reported), then the
    model is tried; the IDs, amounts and dates must still validate.

Field guide: samples/FIELD_GUIDE.md.
"""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, ClassVar, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints

# --- shared field types -------------------------------------------------------


def _to_decimal(value: Any) -> Any:
    """Accept JSON numbers and numeric strings such as "1,200.50". Never booleans."""
    if isinstance(value, bool):
        raise ValueError("boolean is not a number")
    if isinstance(value, str):
        cleaned = value.replace(",", "").replace(" ", "").strip()
        if not cleaned:
            raise ValueError("empty number")
        try:
            return Decimal(cleaned)
        except InvalidOperation as exc:
            raise ValueError(f"not a number: {value!r}") from exc
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    return value


def _finite(value: Decimal) -> Decimal:
    if not value.is_finite():
        raise ValueError("number must be finite")
    return value


Num = Annotated[Decimal, BeforeValidator(_to_decimal), AfterValidator(_finite)]
NonNegNum = Annotated[Num, Field(ge=0)]
PosNum = Annotated[Num, Field(gt=0)]

def _identifier(value: str) -> str:
    """Document numbers contain at least one digit and at most three spaces."""
    if not any(ch.isdigit() for ch in value):
        raise ValueError("identifier must contain at least one digit")
    if value.count(" ") > 3:
        raise ValueError("identifier has too many spaces")
    return value


# Identifiers: letters/digits plus a few separators. Free text never fits here,
# so an instruction hidden in an ID field fails validation.
Ident = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=60,
                      pattern=r"^[A-Za-z0-9][A-Za-z0-9 /_.#\-]{0,59}$"),
    AfterValidator(_identifier),
]
Code = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50, pattern=r"^[A-Za-z0-9_\-]+$")
]
Currency = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z]{3}$")]
Uom = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, min_length=1, max_length=20,
                                       pattern=r"^[A-Za-z0-9_\-]+$")]
EmailAddr = Annotated[
    str, StringConstraints(strip_whitespace=True, to_lower=True, max_length=255,
                           pattern=r"^[^@\s<>\"']+@[^@\s<>\"']+\.[A-Za-z]{2,}$")
]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
TaxId = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z0-9]{5,50}$")]
BankAccount = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9]{6,30}$")]
Ifsc = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Z]{4}0[A-Z0-9]{6}$")]
Days = Annotated[int, Field(ge=0, le=3650)]
LineNo = Annotated[int, Field(ge=1, le=10000)]


class DocBase(BaseModel):
    # Strict by default (internal channel). External matching prunes unknown keys first.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    DOC_TYPE: ClassVar[str] = ""
    document_type: str | None = None


# --- EXTERNAL document types --------------------------------------------------


class InvoiceLineDoc(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line_number: LineNo
    po_line_number: LineNo | None = None
    sku: Code | None = None
    description: Annotated[str, StringConstraints(max_length=2000)] = ""
    quantity: NonNegNum
    uom: Uom
    unit_price: NonNegNum
    tax_rate: NonNegNum = Decimal("0")
    line_amount: NonNegNum


class InvoiceDoc(DocBase):
    DOC_TYPE = "INVOICE"
    invoice_number: Ident
    invoice_date: date
    supplier_name: ShortText
    supplier_code: Code | None = None
    supplier_tax_id: TaxId | None = None
    bank_account: BankAccount | None = None
    ifsc_code: Ifsc | None = None
    contact_email: EmailAddr | None = None
    po_number: Ident | None = None
    original_invoice_number: Ident | None = None
    currency: Currency
    subtotal: NonNegNum
    freight_amount: NonNegNum = Decimal("0")
    tax_amount: NonNegNum = Decimal("0")
    total_amount: NonNegNum
    payment_terms_days: Days
    lines: Annotated[list[InvoiceLineDoc], Field(min_length=1, max_length=500)]


class EmailDoc(DocBase):
    DOC_TYPE = "EMAIL"
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, populate_by_name=True)
    message_id: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    thread_id: Annotated[str, StringConstraints(max_length=255)] | None = None
    sender: EmailAddr = Field(alias="from")
    recipient: EmailAddr = Field(alias="to")
    subject: Annotated[str, StringConstraints(max_length=500)] | None = None
    body: Annotated[str, StringConstraints(max_length=100_000)]
    received_at: datetime


# --- INTERNAL (ERP) document types ----------------------------------------------


class SupplierDoc(DocBase):
    DOC_TYPE = "SUPPLIER"
    supplier_code: Code
    supplier_name: ShortText
    tax_id: TaxId
    bank_account: BankAccount
    ifsc_code: Ifsc
    beneficiary_name: ShortText
    payment_terms_days: Days
    status: Literal["ACTIVE", "BLOCKED", "INACTIVE"] = "ACTIVE"


class SupplierContactDoc(DocBase):
    DOC_TYPE = "SUPPLIER_CONTACT"
    supplier_code: Code
    contact_name: Annotated[str, StringConstraints(min_length=1, max_length=150)]
    email: EmailAddr
    phone: Annotated[str, StringConstraints(max_length=30, pattern=r"^[0-9+()\-\s]{5,30}$")] | None = None
    is_verified: bool = False
    is_active: bool = True


class ItemDoc(DocBase):
    DOC_TYPE = "ITEM"
    sku: Code
    item_name: ShortText
    description: Annotated[str, StringConstraints(max_length=5000)] | None = None
    base_uom: Uom


class UomConversionDoc(DocBase):
    DOC_TYPE = "UOM_CONVERSION"
    sku: Code
    from_uom: Uom
    to_uom: Uom
    conversion_factor: PosNum


class MatchingRuleDoc(DocBase):
    DOC_TYPE = "MATCHING_RULE"
    rule_code: Code
    rule_description: Annotated[str, StringConstraints(min_length=1, max_length=2000)]
    rule_parameters: dict[str, Any] = Field(default_factory=dict)
    effective_from: date
    is_active: bool = True


class UserDoc(DocBase):
    DOC_TYPE = "USER"
    name: Annotated[str, StringConstraints(min_length=1, max_length=150)]
    email: EmailAddr
    role: Literal["AP_APPROVER", "BUYER", "WAREHOUSE_USER", "SUPPLIER_MASTER", "AUDITOR"]
    is_active: bool = True


class PoLineDoc(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line_number: LineNo
    sku: Code
    contract_number: Ident | None = None
    quantity: PosNum
    uom: Uom
    unit_price: NonNegNum
    tax_rate: NonNegNum = Decimal("0")
    line_amount: NonNegNum
    payment_terms_days: Days | None = None


class PurchaseOrderDoc(DocBase):
    DOC_TYPE = "PO"
    po_number: Ident
    supplier_code: Code
    buyer_email: EmailAddr
    order_date: date
    currency: Currency
    freight_amount: NonNegNum = Decimal("0")
    total_amount: NonNegNum
    payment_terms_days: Days
    status: Literal["OPEN", "PARTIALLY_RECEIVED", "FULLY_RECEIVED", "CLOSED", "CANCELLED"] = "OPEN"
    lines: Annotated[list[PoLineDoc], Field(min_length=1, max_length=500)]


class GrLineDoc(BaseModel):
    model_config = ConfigDict(extra="forbid")
    po_line_number: LineNo
    received_quantity: NonNegNum
    rejected_quantity: NonNegNum = Decimal("0")
    returned_quantity: NonNegNum = Decimal("0")
    uom: Uom


class GoodsReceiptDoc(DocBase):
    DOC_TYPE = "GR"
    gr_number: Ident
    po_number: Ident
    receipt_date: date
    status: Literal["PENDING_INSPECTION", "POSTED", "REVERSED", "CANCELLED"] = "POSTED"
    lines: Annotated[list[GrLineDoc], Field(min_length=1, max_length=500)]


class ContractLineDoc(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku: Code
    agreed_unit_price: NonNegNum
    uom: Uom
    minimum_order_quantity: NonNegNum | None = None
    order_multiple: PosNum | None = None
    payment_terms_days: Days | None = None


class ContractDoc(DocBase):
    DOC_TYPE = "CONTRACT"
    contract_number: Ident
    supplier_code: Code
    effective_from: date
    effective_to: date
    currency: Currency
    minimum_order_value: NonNegNum | None = None
    payment_terms_days: Days
    terms_and_conditions: Annotated[str, StringConstraints(max_length=50_000)] | None = None
    status: Literal["ACTIVE", "EXPIRED", "DRAFT", "TERMINATED"] = "ACTIVE"
    lines: Annotated[list[ContractLineDoc], Field(min_length=1, max_length=500)]


class ContractAmendmentDoc(DocBase):
    DOC_TYPE = "CONTRACT_AMENDMENT"
    contract_number: Ident
    sku: Code
    revised_unit_price: NonNegNum
    effective_from: date
    effective_to: date | None = None
    reason: Annotated[str, StringConstraints(min_length=1, max_length=5000)]
    approved_by_email: EmailAddr
    approved_at: datetime
    status: Literal["PENDING", "APPROVED", "REJECTED"] = "APPROVED"


# --- registries -------------------------------------------------------------------

DOC_MODELS: dict[str, type[DocBase]] = {
    m.DOC_TYPE: m
    for m in (
        InvoiceDoc, EmailDoc, SupplierDoc, SupplierContactDoc, ItemDoc, UomConversionDoc,
        MatchingRuleDoc, UserDoc, PurchaseOrderDoc, GoodsReceiptDoc, ContractDoc, ContractAmendmentDoc,
    )
}

EXTERNAL_PERSIST_TYPES = {"INVOICE", "EMAIL"}
INTERNAL_TYPES = {
    "SUPPLIER", "SUPPLIER_CONTACT", "ITEM", "UOM_CONVERSION", "MATCHING_RULE", "USER",
    "PO", "GR", "CONTRACT", "CONTRACT_AMENDMENT",
}
MASTER_DATA_TYPES = {"SUPPLIER", "SUPPLIER_CONTACT", "ITEM", "UOM_CONVERSION", "MATCHING_RULE", "USER"}

# Processing order within the queue: parents before children.
TYPE_PRIORITY = {
    "USER": 10, "SUPPLIER": 10, "ITEM": 10, "MATCHING_RULE": 10,
    "SUPPLIER_CONTACT": 15, "UOM_CONVERSION": 15,
    "CONTRACT": 20, "CONTRACT_AMENDMENT": 25,
    "PO": 30, "GR": 40, "INVOICE": 50, "EMAIL": 60,
}
DEFAULT_PRIORITY = 55

# Free-text fields per type: the only parts of a schema-matched document the LLM
# guardrail needs to read. IDs, amounts and dates are already constrained by the schema.
FREE_TEXT_FIELDS: dict[str, list[str]] = {
    "INVOICE": ["supplier_name", "lines[].description"],
    "EMAIL": ["subject", "body", "from", "to"],
    "SUPPLIER": ["supplier_name", "beneficiary_name"],
    "SUPPLIER_CONTACT": ["contact_name"],
    "ITEM": ["item_name", "description"],
    "MATCHING_RULE": ["rule_description"],
    "USER": ["name"],
    "CONTRACT": ["terms_and_conditions"],
    "CONTRACT_AMENDMENT": ["reason"],
    "PO": [],
    "GR": [],
    "UOM_CONVERSION": [],
}
