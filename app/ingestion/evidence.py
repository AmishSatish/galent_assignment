"""Code checks on anything an LLM produces.

* Extraction: every amount, quantity and ID in the extracted document must appear in
  the raw payload. A model can reformat, but it may not invent money or identifiers.
* Guardrail: a FAIL verdict must quote text that really exists in the payload.
"""

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel

_NUMBER_IN_TEXT = re.compile(r"-?\d[\d,]*(?:\.\d+)?")
_WS = re.compile(r"\s+")

# Positional fields an extractor may legitimately derive (1, 2, 3 ...).
_DERIVED_OK = {"line_number"}
# String fields that are identifiers and must appear verbatim (ignoring case/whitespace).
ID_FIELDS = {
    "invoice_number", "po_number", "original_invoice_number", "supplier_code", "supplier_tax_id",
    "bank_account", "ifsc_code", "contact_email", "sku", "message_id", "sender", "recipient",
    "thread_id",
}


def _norm_decimal(value: Decimal) -> Decimal:
    return value.normalize() if value != 0 else Decimal(0)


def _walk(value: Any):
    if isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _walk(v)
    elif isinstance(value, list):
        for v in value:
            yield from _walk(v)
    else:
        yield value


def payload_numbers(raw: Any) -> set[Decimal]:
    numbers: set[Decimal] = set()
    for leaf in _walk(raw):
        if isinstance(leaf, bool) or leaf is None:
            continue
        if isinstance(leaf, (int, float)):
            try:
                numbers.add(_norm_decimal(Decimal(str(leaf))))
            except InvalidOperation:
                pass
        elif isinstance(leaf, str):
            for token in _NUMBER_IN_TEXT.findall(leaf):
                try:
                    numbers.add(_norm_decimal(Decimal(token.replace(",", ""))))
                except InvalidOperation:
                    pass
    return numbers


def _squash(text: str) -> str:
    return _WS.sub("", text).casefold()


def payload_text(raw: Any) -> str:
    """All string leaves (and keys) joined, whitespace-squashed and casefolded."""
    parts = [str(leaf) for leaf in _walk(raw) if leaf is not None and not isinstance(leaf, bool)]
    return "\u241e".join(_squash(p) for p in parts)


def verify_extraction(doc: BaseModel, raw: Any) -> list[dict]:
    """Return problems: extracted values that do not appear in the raw payload."""
    numbers = payload_numbers(raw)
    text = payload_text(raw)
    problems: list[dict] = []

    def check(model: BaseModel, path: str) -> None:
        for name, info in type(model).model_fields.items():
            value = getattr(model, name)
            where = f"{path}.{name}" if path else name
            # Only values actually supplied are checked; model defaults are not "extracted".
            if name not in model.model_fields_set:
                continue
            if value is None or name in _DERIVED_OK or name == "document_type":
                continue
            if isinstance(value, BaseModel):
                check(value, where)
            elif isinstance(value, list):
                for i, item in enumerate(value):
                    if isinstance(item, BaseModel):
                        check(item, f"{where}[{i}]")
            elif isinstance(value, bool):
                continue
            elif isinstance(value, (Decimal, int)):
                # Zero is allowed: an absent charge stated as 0 can never raise a payment.
                if Decimal(value) != 0 and _norm_decimal(Decimal(value)) not in numbers:
                    problems.append({"field": where, "value": str(value), "problem": "number not found in payload"})
            elif isinstance(value, str) and name in ID_FIELDS:
                if _squash(value) not in text:
                    problems.append({"field": where, "value": value, "problem": "identifier not found in payload"})

    check(doc, "")
    return problems


def verify_quote(quote: str, raw: Any) -> bool:
    """True if the quoted text exists in the payload (ignoring case and whitespace)."""
    q = _squash(quote or "")
    return len(q) >= 4 and q in payload_text(raw)
