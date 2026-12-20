"""The agent's structured output. It is a proposal only: code checks it, a person decides."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Action = Literal[
    "APPROVE_FULL",            # pay the invoice as billed
    "APPROVE_PARTIAL",         # pay a code-computed lower amount (short-pay)
    "HOLD_FOR_RECEIPT",        # wait for goods to be received
    "REQUEST_CREDIT_NOTE",     # ask the supplier for a credit note or corrected invoice
    "REJECT_DUPLICATE",        # the invoice bills something already billed
    "ROUTE_SUPPLIER_MASTER",   # bank, tax or supplier master issue: only that team may act
    "ROUTE_BUYER",             # the buyer must confirm something (price, freight, PO)
    "NEEDS_HUMAN",             # unclear or not enough evidence
]
ACTIONS: tuple[str, ...] = Action.__args__  # type: ignore[attr-defined]
APPROVING = {"APPROVE_FULL", "APPROVE_PARTIAL"}

AmountBasis = Literal["FULL_INVOICE", "RECEIVED_QUANTITY", "AGREED_PRICE", "RECEIVED_QUANTITY_AT_AGREED_PRICE", "NONE"]
EvidenceSource = Literal["invoice", "invoice_line", "purchase_order", "po_line", "goods_receipt",
                         "contract_amendment", "contract", "email", "supplier", "risk_signal"]


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: EvidenceSource = Field(description="Kind of record")
    id: str = Field(description="The record's id exactly as a tool returned it")
    quote: str | None = Field(default=None, description="Short exact text copied from that record, if any (max 300 chars)")
    why: str = Field(description="What this record shows, in one sentence")


class ExceptionExplanation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    check_code: str = Field(description="The failed check's code, e.g. QUANTITY_RECEIVED")
    line_number: int | None = Field(default=None, description="Invoice line number, if the check is per line")
    explanation: str = Field(description="What caused it, based on the evidence")


class DraftEmail(BaseModel):
    model_config = ConfigDict(extra="forbid")
    to: Literal["SUPPLIER", "BUYER", "SUPPLIER_MASTER"] = Field(
        description="Who it is for. Code picks the address from contacts on file; never write an address")
    subject: str
    body: str


class Recommendation(BaseModel):
    """Submit your final recommendation for this invoice. Call this exactly once, at the end."""
    model_config = ConfigDict(extra="forbid")
    action: Action
    amount_basis: AmountBasis = Field(
        description="For APPROVE_FULL use FULL_INVOICE; for APPROVE_PARTIAL pick one of the payable options "
                    "the case lists; for every other action use NONE. Never compute an amount yourself.")
    summary: str = Field(description="Two to four sentences for the approver: what is wrong and why this action")
    exception_explanations: list[ExceptionExplanation]
    evidence: list[Evidence]
    freight_approval_email_id: str | None = Field(
        default=None, description="If an email from the buyer approves the freight, that email's id")
    suggested_po_number: str | None = Field(
        default=None, description="Only if the PO is missing: a PO you believe this invoice belongs to")
    suggestion_basis: str | None = Field(default=None, description="What the PO suggestion is based on")
    confidence: float = Field(ge=0, le=1, description="How sure you are that the action is right")
    draft_email: DraftEmail | None = Field(default=None, description="A message to send, if one is needed")
    questions_for_reviewer: list[str] = Field(default_factory=list)
