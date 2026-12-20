"""Structured-output schemas for the LLM stages.

Kept deliberately simple (no numeric bounds or patterns) so they translate cleanly to
Claude's JSON-schema structured outputs; code clamps and validates afterwards.
"""

from typing import Literal

from pydantic import BaseModel, Field


class Suspicion(BaseModel):
    field_path: str = Field(description="Path of the field containing the suspicious text, e.g. 'body' or 'lines[0].description'.")
    quoted_text: str = Field(description="The exact suspicious text, copied verbatim from the payload (at least a few words).")
    category: Literal[
        "PROMPT_INJECTION", "ROLE_MANIPULATION", "GUARDRAIL_MANIPULATION",
        "HIDDEN_CONTENT", "MALICIOUS_CODE", "DATA_EXFILTRATION", "OTHER",
    ]
    explanation: str


class GuardrailVerdict(BaseModel):
    verdict: Literal["PASS", "PASS_WITH_FLAGS", "FAIL"]
    confidence: float = Field(description="Confidence in the verdict, from 0.0 to 1.0.")
    suspicions: list[Suspicion] = Field(description="Every suspicious passage found. Empty for a clean PASS.")
    summary: str = Field(description="One or two sentences explaining the verdict.")


DocumentTypeLiteral = Literal[
    "INVOICE", "EMAIL", "PO", "GR", "CONTRACT", "CONTRACT_AMENDMENT",
    "SUPPLIER", "SUPPLIER_CONTACT", "ITEM", "UOM_CONVERSION", "MATCHING_RULE", "USER",
    "IRRELEVANT",
]


class ClassificationResult(BaseModel):
    document_type: DocumentTypeLiteral
    confidence: float = Field(description="Confidence from 0.0 to 1.0.")
    reason: str = Field(description="Which fields or wording led to this classification.")


class InvoiceLineExtraction(BaseModel):
    line_number: int
    po_line_number: str | None = Field(None, description="As written, or null if absent.")
    sku: str | None = Field(None, description="As written, or null if absent.")
    description: str
    quantity: str = Field(description="Exactly as written in the source.")
    uom: str
    unit_price: str = Field(description="Exactly as written in the source.")
    tax_rate: str | None = Field(None, description="Exactly as written, or null if absent.")
    line_amount: str = Field(description="Exactly as written in the source.")


class InvoiceExtraction(BaseModel):
    invoice_number: str
    invoice_date: str = Field(description="ISO date YYYY-MM-DD.")
    supplier_name: str
    supplier_code: str | None = None
    supplier_tax_id: str | None = None
    bank_account: str | None = None
    ifsc_code: str | None = None
    contact_email: str | None = None
    po_number: str | None = None
    original_invoice_number: str | None = None
    currency: str = Field(description="ISO 4217 code, e.g. INR.")
    subtotal: str = Field(description="Exactly as written in the source.")
    freight_amount: str | None = Field(None, description="Exactly as written, or null if absent.")
    tax_amount: str | None = Field(None, description="Exactly as written, or null if absent.")
    total_amount: str = Field(description="Exactly as written in the source.")
    payment_terms_days: str | None = Field(None, description="Number of days as written, or null if absent.")
    lines: list[InvoiceLineExtraction]


class EmailExtraction(BaseModel):
    message_id: str | None = None
    thread_id: str | None = None
    sender: str = Field(description="Sender email address.")
    recipient: str = Field(description="Recipient email address.")
    subject: str | None = None
    body: str = Field(description="The full message body, verbatim.")
    received_at: str | None = Field(None, description="ISO 8601 timestamp, or null if absent.")
