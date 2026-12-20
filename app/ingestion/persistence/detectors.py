"""Pure text detectors used to raise risk signals and suggest email links."""

import difflib
import re

from app.ingestion.normalize import normalize_invoice_number

PO_PATTERN = re.compile(r"\bPO[\s#:\-]*(\d{4})[\-/](\d{3,6})\b", re.I)
GR_PATTERN = re.compile(r"\bGRN?[\s#:\-]*(\d{4})[\-/](\d{3,6})\b", re.I)
INVOICE_PATTERN = re.compile(
    r"\b(?:invoice|inv)\b\.?\s*(?:no\.?|number|num|#|:)?\s*#?\s*([A-Z0-9][A-Z0-9\-/]{2,40})"
    r"|\b(INV[\-/][A-Z0-9][A-Z0-9\-/]{1,40})\b",
    re.I,
)

BANK_CHANGE = re.compile(
    r"\b(bank|account|a/c|ifsc|beneficiary|remittance)\b[^.\n]{0,60}\b(change[ds]?|updated?|new|revised|different|switch(ed)?)\b"
    r"|\b(change[ds]?|updated?|new|revised|switch(ed)?)\b[^.\n]{0,60}\b(bank|account details|a/c|ifsc|beneficiary|remittance)\b",
    re.I,
)
URGENCY = re.compile(
    r"\b(urgent(ly)?|immediately|asap|right away|today itself|within 24 hours|final (notice|reminder)|"
    r"overdue|legal action|without (any )?delay|before end of day|eod)\b",
    re.I,
)


def find_po_numbers(text: str) -> list[str]:
    return sorted({f"PO-{y}-{n}" for y, n in PO_PATTERN.findall(text or "")})


def find_gr_numbers(text: str) -> list[str]:
    return sorted({f"GRN-{y}-{n}" for y, n in GR_PATTERN.findall(text or "")})


def find_invoice_numbers(text: str) -> list[str]:
    """Normalised invoice-number candidates (looked up against invoices afterwards)."""
    out = set()
    for a, b in INVOICE_PATTERN.findall(text or ""):
        token = (a or b).strip(".,;:)-/")
        if len(token) >= 3 and any(ch.isdigit() for ch in token):
            out.add(normalize_invoice_number(token))
    return sorted(out)


def bank_change_match(text: str) -> str | None:
    m = BANK_CHANGE.search(text or "")
    return m.group(0) if m else None


def urgency_match(text: str) -> str | None:
    m = URGENCY.search(text or "")
    return m.group(0) if m else None


def lookalike_of(domain: str, known_domains: set[str], threshold: float = 0.8) -> str | None:
    """A known domain this one imitates (similar but not equal), e.g. acme-steeI.example."""
    if not domain or domain in known_domains:
        return None
    best, best_ratio = None, 0.0
    for known in known_domains:
        ratio = difflib.SequenceMatcher(None, domain, known).ratio()
        if ratio > best_ratio:
            best, best_ratio = known, ratio
    return best if best_ratio >= threshold else None


def mask_account(value: str | None) -> str | None:
    if not value:
        return value
    return f"…{value[-4:]}" if len(value) > 4 else value
