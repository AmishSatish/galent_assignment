"""Which actions code accepts for a given set of failed checks.

The agent is told this list up front, and the validator enforces it afterwards.
"""

from app.agent.schemas import ACTIONS
from app.matching.checks import MatchResult

# Only the supplier master team may act on these. Nothing may be paid while they are open.
SUPPLIER_MASTER_ONLY = {"SUPPLIER_KNOWN", "SUPPLIER_ACTIVE", "BANK_MATCHES_MASTER", "TAX_ID_MATCHES_MASTER"}

# No payment can be proposed while any of these fail: there is no reliable 3-way match.
APPROVAL_BLOCKERS = SUPPLIER_MASTER_ONLY | {
    "PO_FOUND", "SUPPLIER_MATCHES_PO", "PO_OPEN", "CURRENCY_MATCHES_PO", "INVOICE_DATE_VALID",
    "NOT_SUPERSEDED", "ORIGINAL_INVOICE", "UOM_CONVERTIBLE", "SKU_MATCHES_PO",
}

# The invoice as billed is wrong: a short-pay at a code-computed amount is possible, full payment is not.
FULL_BLOCKERS = {"LINE_AMOUNT", "SUBTOTAL", "TAX_AMOUNT", "TOTAL", "TAX_RATE_MATCHES_PO", "LINE_ON_PO",
                 "QUANTITY_RECEIVED", "QUANTITY_WITHIN_PO", "PRICE_TOLERANCE"}


def high_risk_signals(result: MatchResult) -> list[dict]:
    for c in result.exceptions:
        if c.code == "RISK_SIGNALS" and isinstance(c.actual, list):
            return [s for s in c.actual if s.get("severity") == "HIGH"]
    return []


def duplicate_indicated(result: MatchResult) -> bool:
    for c in result.exceptions:
        if c.code == "ORIGINAL_INVOICE":
            return True
        if c.code == "RISK_SIGNALS" and isinstance(c.actual, list) and any(
                s.get("code") == "POSSIBLE_DUPLICATE_INVOICE" for s in c.actual):
            return True
    return any(l.allocated_elsewhere_base > 0 for l in result.lines)


def allowed_actions(result: MatchResult) -> list[str]:
    failed = result.failed_codes()
    if failed & SUPPLIER_MASTER_ONLY:
        allowed = {"ROUTE_SUPPLIER_MASTER", "NEEDS_HUMAN"}
    else:
        allowed = set(ACTIONS)
        if failed & APPROVAL_BLOCKERS or high_risk_signals(result):
            allowed -= {"APPROVE_FULL", "APPROVE_PARTIAL"}
        if failed & FULL_BLOCKERS:
            allowed.discard("APPROVE_FULL")
    if duplicate_indicated(result):
        allowed.add("REJECT_DUPLICATE")
    else:
        allowed.discard("REJECT_DUPLICATE")
    return [a for a in ACTIONS if a in allowed]
