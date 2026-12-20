"""Deterministic invoice checks: 3-way match (PO, goods receipt, invoice), units,
arithmetic, price tolerance, freight, master data and open risk signals.

Pure functions over a Snapshot. Every check is kept, passed or failed, because the
full list is the evidence a person sees before approving.

Severity:
  BLOCK  a failure makes the invoice an exception (the agent is asked to look at it)
  WARN   shown to the approver; does not stop a clean match
  INFO   context only

Money is compared to the paisa with a ₹1 rounding allowance (ARITH_TOLERANCE).
Quantities are compared in the item's base unit, after converting every unit.
"""

import hashlib
import json
from dataclasses import asdict, dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from app.matching.facts import AmendmentFacts, InvoiceLineFacts, POLineFacts, Snapshot

BLOCK, WARN, INFO = "BLOCK", "WARN", "INFO"
CLEAN, EXCEPTIONS, AWAITING_RECEIPT = "CLEAN", "EXCEPTIONS", "AWAITING_RECEIPT"

ARITH_TOLERANCE = Decimal("1.00")
CENT = Decimal("0.01")
ZERO = Decimal(0)

# Amount bases the agent may choose from. Code computes every number; the agent only picks.
FULL_INVOICE = "FULL_INVOICE"
RECEIVED_QUANTITY = "RECEIVED_QUANTITY"
AGREED_PRICE = "AGREED_PRICE"
RECEIVED_QUANTITY_AT_AGREED_PRICE = "RECEIVED_QUANTITY_AT_AGREED_PRICE"
AMOUNT_BASES = (FULL_INVOICE, RECEIVED_QUANTITY, AGREED_PRICE, RECEIVED_QUANTITY_AT_AGREED_PRICE)

DEFAULT_PRICE_TOLERANCE = {"max_pct": 2, "max_amount": 2000}


def money(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def n(x: Decimal) -> str:
    """Decimal for messages: no exponent, no trailing zeros (2000, 12.5, 0.125)."""
    return format(x.normalize(), "f") if x == x else str(x)


def _plain(v: Any) -> Any:
    if isinstance(v, Decimal):
        # money keeps its two decimals (22125.00); longer scales are trimmed (2000.000000 -> 2000)
        return str(v) if v.as_tuple().exponent >= -2 and "E" not in str(v) else n(v)
    if isinstance(v, UUID):
        return str(v)
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v


def mask(account: str | None) -> str | None:
    if not account:
        return account
    return "•" * max(len(account) - 4, 0) + account[-4:]


@dataclass
class Check:
    code: str
    group: str
    passed: bool
    severity: str
    message: str
    expected: Any = None
    actual: Any = None
    variance: Decimal | None = None
    line_number: int | None = None
    invoice_line_id: UUID | None = None
    rule_code: str | None = None
    evidence: dict = field(default_factory=dict)

    @property
    def is_exception(self) -> bool:
        return not self.passed and self.severity == BLOCK


@dataclass
class LineCalc:
    invoice_line_id: UUID
    line_number: int
    po_line_id: UUID | None = None
    po_line_number: int | None = None
    sku: str | None = None
    base_uom: str | None = None
    invoiced_quantity: Decimal = ZERO
    invoiced_uom: str = ""
    qty_base: Decimal | None = None
    received_base: Decimal = ZERO
    allocated_elsewhere_base: Decimal = ZERO
    available_base: Decimal = ZERO
    payable_base: Decimal = ZERO          # min(invoiced, available)
    invoice_price_base: Decimal | None = None
    po_price_base: Decimal | None = None
    reference_price_base: Decimal | None = None
    reference_source: str | None = None   # PO or AMENDMENT
    amendment: dict | None = None
    tax_rate_invoice: Decimal = ZERO
    tax_rate_po: Decimal | None = None
    overcharge: Decimal = ZERO
    gr_numbers: list[str] = field(default_factory=list)
    matched_by: str | None = None         # LINE_NUMBER or SKU


@dataclass
class MatchResult:
    outcome: str
    checks: list[Check]
    lines: list[LineCalc]
    price: dict
    freight: dict
    payable: dict[str, Decimal]
    max_payable: Decimal
    rule_versions: dict
    fingerprint: str = ""

    @property
    def exceptions(self) -> list[Check]:
        return [c for c in self.checks if c.is_exception]

    def failed_codes(self) -> set[str]:
        return {c.code for c in self.exceptions}

    def to_json(self) -> dict:
        return _plain({
            "outcome": self.outcome,
            "checks": [asdict(c) for c in self.checks],
            "lines": [asdict(l) for l in self.lines],
            "price": self.price, "freight": self.freight,
            "payable": self.payable, "max_payable": self.max_payable,
            "rule_versions": self.rule_versions, "fingerprint": self.fingerprint,
            "summary": {"checks": len(self.checks), "failed": len(self.exceptions),
                        "warnings": sum(1 for c in self.checks if not c.passed and c.severity == WARN)},
        })


# --- helpers -----------------------------------------------------------------------------


def _factor(snap: Snapshot, item_id: UUID, uom: str, base_uom: str) -> Decimal | None:
    if uom == base_uom:
        return Decimal(1)
    return snap.factors.get((item_id, uom))


def _rule(snap: Snapshot, code: str) -> dict | None:
    return snap.rules.get(code)


def _amendment_for(snap: Snapshot, pl: POLineFacts, on) -> AmendmentFacts | None:
    if pl.contract_line_id is None:
        return None
    found = [a for a in snap.amendments
             if a.contract_line_id == pl.contract_line_id and a.status == "APPROVED"
             and a.effective_from <= on and (a.effective_to is None or on <= a.effective_to)]
    return max(found, key=lambda a: a.effective_from) if found else None


def _resolve_po_line(snap: Snapshot, line: InvoiceLineFacts) -> tuple[POLineFacts | None, str | None]:
    po = snap.po
    if po is None:
        return None, None
    if line.po_line_id and line.po_line_id in po.lines:
        return po.lines[line.po_line_id], "LINE_NUMBER"
    if line.sku:
        same = [pl for pl in po.lines.values() if pl.sku == line.sku]
        if len(same) == 1:
            return same[0], "SKU"
    return None, None


# --- the checks ---------------------------------------------------------------------------


def run_checks(snap: Snapshot) -> MatchResult:
    inv, sup, po = snap.invoice, snap.supplier, snap.po
    checks: list[Check] = []

    def add(code, group, passed, message, severity=BLOCK, **kw):
        checks.append(Check(code=code, group=group, passed=passed, severity=severity, message=message, **kw))

    # ---- header: supplier and master data
    if sup is None:
        add("SUPPLIER_KNOWN", "Supplier", False,
            f"Supplier '{inv.reported_supplier_name}' (code {inv.reported_supplier_code or 'not given'}) "
            "is not in the supplier master.", actual=inv.reported_supplier_code)
    else:
        add("SUPPLIER_KNOWN", "Supplier", True, f"Supplier {sup.supplier_code} {sup.supplier_name}.",
            severity=INFO, actual=sup.supplier_code)
        add("SUPPLIER_ACTIVE", "Supplier", sup.status == "ACTIVE",
            f"Supplier status is {sup.status}.", expected="ACTIVE", actual=sup.status)
        if inv.reported_tax_id:
            same = inv.reported_tax_id.strip().upper() == (sup.tax_id or "").strip().upper()
            add("TAX_ID_MATCHES_MASTER", "Supplier", same,
                "Tax ID matches the supplier master." if same else
                "Tax ID on the invoice differs from the supplier master. Only the supplier master team can change it.",
                expected=sup.tax_id, actual=inv.reported_tax_id)
        else:
            add("TAX_ID_MATCHES_MASTER", "Supplier", True, "No tax ID on the invoice; the master's is used.",
                severity=INFO)
        if inv.reported_bank_account or inv.reported_ifsc_code:
            bank_ok = (not inv.reported_bank_account or inv.reported_bank_account == sup.bank_account)
            ifsc_ok = (not inv.reported_ifsc_code or inv.reported_ifsc_code.upper() == (sup.ifsc_code or "").upper())
            ok = bank_ok and ifsc_ok
            add("BANK_MATCHES_MASTER", "Supplier", ok,
                "Bank account and IFSC match the supplier master." if ok else
                "Bank details on the invoice differ from the supplier master. Payment may only go to the master "
                "account; only the supplier master team can change it, after calling a contact on file.",
                expected={"bank_account": mask(sup.bank_account), "ifsc_code": sup.ifsc_code},
                actual={"bank_account": mask(inv.reported_bank_account), "ifsc_code": inv.reported_ifsc_code})
        else:
            add("BANK_MATCHES_MASTER", "Supplier", True,
                "No bank details on the invoice; payment goes to the master account.", severity=INFO)

    # ---- header: purchase order
    if po is None:
        add("PO_FOUND", "Purchase order", False,
            f"PO {inv.reported_po_number} is not in the ERP." if inv.reported_po_number else "The invoice has no PO number.",
            actual=inv.reported_po_number)
    else:
        add("PO_FOUND", "Purchase order", True, f"PO {po.po_number}.", severity=INFO, actual=po.po_number)
        reported = (inv.reported_po_number or "").strip().upper()
        if reported != po.po_number.upper():
            add("PO_NUMBER_AS_PRINTED", "Purchase order", False,
                (f"The invoice says PO {inv.reported_po_number}" if reported else "The invoice has no PO number")
                + f"; it was linked to {po.po_number} afterwards. Check the link before approving.",
                severity=WARN, expected=po.po_number, actual=inv.reported_po_number)
        if sup is not None:
            add("SUPPLIER_MATCHES_PO", "Purchase order", po.supplier_id == sup.supplier_id,
                "The PO is for this supplier." if po.supplier_id == sup.supplier_id else
                f"PO {po.po_number} belongs to a different supplier.")
        add("PO_OPEN", "Purchase order", po.status not in ("CLOSED", "CANCELLED"),
            f"PO status is {po.status}.", actual=po.status)
        add("CURRENCY_MATCHES_PO", "Purchase order", inv.currency == po.currency,
            f"Currency {inv.currency}" + ("" if inv.currency == po.currency else f", PO is in {po.currency}") + ".",
            expected=po.currency, actual=inv.currency)
        add("PAYMENT_TERMS_MATCH_PO", "Purchase order", inv.payment_terms_days == po.payment_terms_days,
            f"Payment terms {inv.payment_terms_days} days" +
            ("." if inv.payment_terms_days == po.payment_terms_days else
             f"; the PO says {po.payment_terms_days}. Payment follows the PO terms."),
            severity=WARN if inv.payment_terms_days != po.payment_terms_days else INFO,
            expected=po.payment_terms_days, actual=inv.payment_terms_days)
        date_ok = po.order_date <= inv.invoice_date <= snap.today
        add("INVOICE_DATE_VALID", "Purchase order", date_ok,
            f"Invoice date {inv.invoice_date.isoformat()}" + ("." if date_ok else
            (f" is before the PO date {po.order_date.isoformat()}." if inv.invoice_date < po.order_date
             else " is in the future.")),
            expected={"from": po.order_date, "to": snap.today}, actual=inv.invoice_date)

    add("NOT_SUPERSEDED", "Invoice", inv.status != "SUPERSEDED",
        "Not replaced by a corrected invoice." if inv.status != "SUPERSEDED" else
        "This invoice has been replaced by a corrected invoice.", severity=BLOCK if inv.status == "SUPERSEDED" else INFO)
    if snap.original is not None:
        o = snap.original
        paid = o.status in ("APPROVED", "PAYMENT_RELEASED")
        add("ORIGINAL_INVOICE", "Invoice", not paid,
            f"Corrects invoice {o.invoice_number} (status {o.status})." +
            (" That invoice is already approved, so paying this one would pay twice." if paid else
             " Approving this one marks the original as superseded."),
            severity=BLOCK if paid else INFO, actual={"original": o.invoice_number, "status": o.status})

    # ---- arithmetic
    lines_sum = sum((l.line_amount for l in inv.lines), ZERO)
    tax_calc = sum((money(l.line_amount * l.tax_rate / 100) for l in inv.lines), ZERO)
    for l in inv.lines:
        calc = money(l.quantity * l.unit_price)
        ok = abs(calc - l.line_amount) <= ARITH_TOLERANCE
        add("LINE_AMOUNT", "Arithmetic", ok,
            f"Line {l.line_number}: {n(l.quantity)} × {n(l.unit_price)} = {calc}" +
            ("." if ok else f", but the line says {l.line_amount}."),
            severity=BLOCK if not ok else INFO, expected=calc, actual=l.line_amount,
            variance=l.line_amount - calc, line_number=l.line_number, invoice_line_id=l.invoice_line_id)
    ok = abs(lines_sum - inv.subtotal) <= ARITH_TOLERANCE
    add("SUBTOTAL", "Arithmetic", ok, f"Lines add up to {lines_sum}" + ("." if ok else f"; subtotal says {inv.subtotal}."),
        severity=BLOCK if not ok else INFO, expected=lines_sum, actual=inv.subtotal, variance=inv.subtotal - lines_sum)
    ok = abs(tax_calc - inv.tax_amount) <= ARITH_TOLERANCE
    add("TAX_AMOUNT", "Arithmetic", ok, f"Tax at the line rates is {tax_calc}" + ("." if ok else f"; invoice says {inv.tax_amount}."),
        severity=BLOCK if not ok else INFO, expected=tax_calc, actual=inv.tax_amount, variance=inv.tax_amount - tax_calc)
    total_calc = inv.subtotal + inv.freight_amount + inv.tax_amount
    ok = abs(total_calc - inv.total_amount) <= ARITH_TOLERANCE
    add("TOTAL", "Arithmetic", ok,
        f"Subtotal + freight + tax = {total_calc}" + ("." if ok else f"; total says {inv.total_amount}."),
        severity=BLOCK if not ok else INFO, expected=total_calc, actual=inv.total_amount,
        variance=inv.total_amount - total_calc)

    # ---- lines: 3-way match in base units
    gr_rule = _rule(snap, "GR_BEFORE_INVOICE")
    qty_rule = _rule(snap, "QUANTITY_TOLERANCE")
    qty_pct = Decimal(str(((qty_rule or {}).get("params") or {}).get("max_pct", 0)))
    consumed: dict[UUID, Decimal] = {}        # base qty used by earlier lines of this invoice
    calcs: list[LineCalc] = []

    for l in inv.lines:
        lc = LineCalc(invoice_line_id=l.invoice_line_id, line_number=l.line_number, sku=l.sku,
                      invoiced_quantity=l.quantity, invoiced_uom=l.uom, tax_rate_invoice=l.tax_rate)
        calcs.append(lc)
        kw = {"line_number": l.line_number, "invoice_line_id": l.invoice_line_id}
        pl, how = _resolve_po_line(snap, l)
        if pl is None:
            add("LINE_ON_PO", "Lines", False,
                f"Line {l.line_number} ({l.sku or 'no SKU'}) does not match a line on the PO.",
                actual={"po_line_number": l.reported_po_line_number, "sku": l.sku}, **kw)
            continue
        lc.po_line_id, lc.po_line_number, lc.base_uom, lc.matched_by = pl.po_line_id, pl.line_number, pl.base_uom, how
        lc.tax_rate_po = pl.tax_rate
        if how == "SKU":
            add("LINE_ON_PO", "Lines", True,
                f"Line {l.line_number} has no valid PO line number; matched to PO line {pl.line_number} by SKU "
                f"{pl.sku}. This is a suggestion: confirm it when approving.",
                severity=WARN, expected={"po_line_number": pl.line_number}, actual={"po_line_number": l.reported_po_line_number}, **kw)
        else:
            add("LINE_ON_PO", "Lines", True, f"Line {l.line_number} is PO line {pl.line_number}.", severity=INFO, **kw)
        if l.sku and l.sku != pl.sku:
            add("SKU_MATCHES_PO", "Lines", False, f"Line {l.line_number}: SKU {l.sku}, but PO line {pl.line_number} is {pl.sku}.",
                expected=pl.sku, actual=l.sku, **kw)

        f_inv = _factor(snap, pl.item_id, l.uom, pl.base_uom)
        f_po = _factor(snap, pl.item_id, pl.uom, pl.base_uom)
        if f_inv is None or f_po is None:
            missing = l.uom if f_inv is None else pl.uom
            add("UOM_CONVERTIBLE", "Lines", False,
                f"Line {l.line_number}: no conversion from {missing} to {pl.base_uom} for {pl.sku}.",
                expected=pl.base_uom, actual=missing, **kw)
            continue
        if l.uom != pl.uom:
            add("UOM_CONVERTIBLE", "Lines", True,
                f"Line {l.line_number}: invoiced in {l.uom}, ordered in {pl.uom}; compared in {pl.base_uom} "
                f"(1 {l.uom} = {n(f_inv)} {pl.base_uom}, 1 {pl.uom} = {n(f_po)} {pl.base_uom}).",
                severity=INFO, **kw)

        lc.qty_base = l.quantity * f_inv
        lc.invoice_price_base = l.unit_price / f_inv
        lc.po_price_base = pl.unit_price / f_po

        ok = l.tax_rate == pl.tax_rate
        add("TAX_RATE_MATCHES_PO", "Lines", ok,
            f"Line {l.line_number}: tax rate {n(l.tax_rate)}%" + ("." if ok else f"; the PO line has {n(pl.tax_rate)}%."),
            severity=BLOCK if not ok else INFO, expected=pl.tax_rate, actual=l.tax_rate, **kw)

        # received (net, posted, optionally on or before the invoice date)
        received = ZERO
        bad_unit = None
        for r in snap.receipts:
            if r.po_line_id != pl.po_line_id or r.status != "POSTED":
                continue
            if gr_rule and r.receipt_date > inv.invoice_date:
                continue
            f_gr = _factor(snap, pl.item_id, r.uom, pl.base_uom)
            if f_gr is None:
                bad_unit = r.uom
                continue
            received += r.net_quantity * f_gr
            lc.gr_numbers.append(r.gr_number)
        if bad_unit:
            add("UOM_CONVERTIBLE", "Lines", False,
                f"Line {l.line_number}: a goods receipt is in {bad_unit}, which has no conversion to {pl.base_uom}.",
                expected=pl.base_uom, actual=bad_unit, **kw)
        lc.received_base = received
        lc.allocated_elsewhere_base = snap.allocated_base.get(pl.po_line_id, ZERO)
        used = consumed.get(pl.po_line_id, ZERO)
        lc.available_base = max(received - lc.allocated_elsewhere_base - used, ZERO)
        allowed_qty = lc.available_base * (1 + qty_pct / 100)
        ok = lc.qty_base <= allowed_qty
        po_remaining = pl.quantity * f_po - lc.allocated_elsewhere_base - used
        # payable: received, not billed yet, and still open on the PO line
        lc.payable_base = max(min(lc.qty_base, lc.available_base, po_remaining), ZERO)
        consumed[pl.po_line_id] = used + lc.payable_base
        gr_note = f" (goods receipts {', '.join(sorted(set(lc.gr_numbers)))})" if lc.gr_numbers else " (no posted goods receipt)"
        add("QUANTITY_RECEIVED", "Lines", ok,
            f"Line {l.line_number}: invoiced {n(lc.qty_base)} {pl.base_uom}; received and not yet invoiced "
            f"{n(lc.available_base)} {pl.base_uom}{gr_note}." +
            ("" if ok else " Orvane pays only for what has been received."),
            expected=lc.available_base, actual=lc.qty_base, variance=lc.qty_base - lc.available_base,
            rule_code="QUANTITY_TOLERANCE", evidence={"received": received, "approved_on_other_invoices": lc.allocated_elsewhere_base,
                                                     "earlier_lines_of_this_invoice": used, "gr_numbers": sorted(set(lc.gr_numbers)),
                                                     "only_receipts_on_or_before_invoice_date": bool(gr_rule)}, **kw)
        ok = lc.qty_base <= po_remaining
        add("QUANTITY_WITHIN_PO", "Lines", ok,
            f"Line {l.line_number}: {n(lc.qty_base)} {pl.base_uom} invoiced; the PO line has "
            f"{n(max(po_remaining, ZERO))} {pl.base_uom} left to invoice.",
            severity=BLOCK if not ok else INFO, expected=po_remaining, actual=lc.qty_base, **kw)

        # reference price: the contract amendment in force on the invoice date, else the PO price
        am = _amendment_for(snap, pl, inv.invoice_date)
        f_am = _factor(snap, pl.item_id, am.uom, pl.base_uom) if am else None
        if am and f_am is not None:
            lc.reference_price_base = am.revised_unit_price / f_am
            lc.reference_source = "AMENDMENT"
            lc.amendment = {"amendment_id": am.amendment_id, "contract_number": am.contract_number,
                            "revised_unit_price": am.revised_unit_price, "uom": am.uom,
                            "effective_from": am.effective_from, "approved_by": am.approved_by, "reason": am.reason}
        else:
            lc.reference_price_base = lc.po_price_base
            lc.reference_source = "PO"
        diff = lc.invoice_price_base - lc.reference_price_base
        lc.overcharge = max(diff, ZERO) * lc.qty_base
        shown = lambda p: money(p * f_inv)  # noqa: E731  price per invoiced unit
        if diff <= 0:
            msg = f"Line {l.line_number}: price {n(l.unit_price)}/{l.uom} is within the agreed {shown(lc.reference_price_base)}/{l.uom}"
            if lc.reference_source == "AMENDMENT" and lc.reference_price_base > lc.po_price_base:
                msg += (f". Above the PO price {shown(lc.po_price_base)}, explained by contract amendment on "
                        f"{am.contract_number} effective {am.effective_from.isoformat()}, approved by {am.approved_by}: {am.reason}")
            add("UNIT_PRICE", "Lines", True, msg + ".", severity=INFO,
                expected=shown(lc.reference_price_base), actual=l.unit_price, **kw)
        else:
            add("UNIT_PRICE", "Lines", False,
                f"Line {l.line_number}: price {n(l.unit_price)}/{l.uom} is above the agreed "
                f"{shown(lc.reference_price_base)}/{l.uom} ({'contract amendment' if lc.reference_source == 'AMENDMENT' else 'PO'}); "
                f"overcharge {money(lc.overcharge)}. See the invoice tolerance check.",
                severity=WARN, expected=shown(lc.reference_price_base), actual=l.unit_price,
                variance=money(lc.overcharge), **kw)

    # ---- invoice-level price tolerance: lower of max_pct and max_amount
    tol_rule = _rule(snap, "PRICE_TOLERANCE")
    tol = {**DEFAULT_PRICE_TOLERANCE, **((tol_rule or {}).get("params") or {})}
    pct, cap = Decimal(str(tol["max_pct"])), Decimal(str(tol["max_amount"]))
    matched = [c for c in calcs if c.qty_base is not None and c.reference_price_base is not None]
    agreed_value = money(sum((c.qty_base * c.reference_price_base for c in matched), ZERO))
    overcharge = money(sum((c.overcharge for c in matched), ZERO))
    allowed = money(min(agreed_value * pct / 100, cap))
    within = overcharge <= allowed
    price = {"overcharge": overcharge, "agreed_value": agreed_value, "allowed": allowed, "max_pct": pct,
             "max_amount": cap, "within_tolerance": within,
             "rule": f"PRICE_TOLERANCE v{tol_rule['version']}" if tol_rule else "built-in default (2% or ₹2,000)"}
    if overcharge > 0:
        add("PRICE_TOLERANCE", "Price", within,
            f"Price variance {overcharge} on agreed value {agreed_value}; allowed is the lower of {n(pct)}% and "
            f"₹{n(cap)}, which is {allowed}." + (" Within tolerance: the invoice price is accepted." if within else
                                                     " Above tolerance and not explained by a contract amendment."),
            expected=allowed, actual=overcharge, variance=overcharge - allowed, rule_code="PRICE_TOLERANCE")
    else:
        add("PRICE_TOLERANCE", "Price", True, "No line is priced above the agreed price.", severity=INFO,
            rule_code="PRICE_TOLERANCE")

    # ---- freight: on the PO, or approved by the buyer in writing (the agent looks for that)
    po_freight = po.freight_amount if po else ZERO
    covered = min(inv.freight_amount, po_freight)
    freight = {"invoiced": inv.freight_amount, "on_po": po_freight, "covered_by_po": covered,
               "uncovered": inv.freight_amount - covered}
    if inv.freight_amount <= 0:
        add("FREIGHT", "Freight", True, "No freight charged.", severity=INFO, rule_code="FREIGHT_APPROVAL")
    elif inv.freight_amount <= po_freight:
        add("FREIGHT", "Freight", True, f"Freight {inv.freight_amount} is on the PO ({po_freight}).",
            severity=INFO, rule_code="FREIGHT_APPROVAL")
    else:
        add("FREIGHT", "Freight", False,
            f"Freight {inv.freight_amount} is not on the PO (PO freight {po_freight}). It is payable only if the "
            f"buyer approved it in writing.", expected=po_freight, actual=inv.freight_amount,
            variance=inv.freight_amount - po_freight, rule_code="FREIGHT_APPROVAL")

    # ---- open risk signals from intake
    open_sigs = [s for s in snap.signals]
    serious = [s for s in open_sigs if s.severity in ("HIGH", "MEDIUM")]
    if serious:
        add("RISK_SIGNALS", "Risk", False,
            "Open risk signals: " + "; ".join(f"{s.severity} {s.code}: {s.explanation}" for s in serious),
            actual=[{"signal_id": s.signal_id, "code": s.code, "severity": s.severity} for s in serious])
    elif open_sigs:
        add("RISK_SIGNALS", "Risk", False, "Low risk signals: " + "; ".join(s.code for s in open_sigs), severity=WARN)
    else:
        add("RISK_SIGNALS", "Risk", True, "No open risk signals.", severity=INFO)

    # ---- outcome
    failed = {c.code for c in checks if c.is_exception}
    received_any = sum((c.received_base for c in calcs), ZERO) > 0
    if not failed:
        outcome = CLEAN
    elif failed == {"QUANTITY_RECEIVED"} and not received_any:
        outcome = AWAITING_RECEIPT
    else:
        outcome = EXCEPTIONS

    payable = _payable(snap, calcs, within, covered)
    result = MatchResult(
        outcome=outcome, checks=checks, lines=calcs, price=price, freight=freight, payable=payable,
        max_payable=payable[RECEIVED_QUANTITY_AT_AGREED_PRICE],
        rule_versions={k: v.get("version") for k, v in snap.rules.items()},
    )
    result.fingerprint = fingerprint(result)
    return result


def _payable(snap: Snapshot, calcs: list[LineCalc], within: bool, freight_covered: Decimal) -> dict[str, Decimal]:
    """The amounts a person could approve. Lines that do not match the PO count as zero."""

    def total(received_only: bool, agreed_price: bool) -> Decimal:
        amount = ZERO
        for c in calcs:
            if c.qty_base is None or c.invoice_price_base is None:
                continue
            qty = c.payable_base if received_only else c.qty_base
            price = c.invoice_price_base
            if agreed_price and not within and c.reference_price_base is not None:
                price = min(price, c.reference_price_base)
            line = money(qty * price)
            rate = min(c.tax_rate_invoice, c.tax_rate_po) if c.tax_rate_po is not None else c.tax_rate_invoice
            amount += line + money(line * rate / 100)
        return money(amount + freight_covered)

    return {
        FULL_INVOICE: snap.invoice.total_amount,
        RECEIVED_QUANTITY: total(True, False),
        AGREED_PRICE: total(False, True),
        RECEIVED_QUANTITY_AT_AGREED_PRICE: total(True, True),
    }


def fingerprint(result: MatchResult) -> str:
    """Changes when any fact that the proposal relies on changes (used at approval time)."""
    basis = {
        "outcome": result.outcome,
        "checks": sorted((c.code, c.line_number or 0, c.passed) for c in result.checks),
        "lines": [(str(c.invoice_line_id), str(c.qty_base), str(c.available_base), str(c.reference_price_base))
                  for c in result.lines],
        "payable": {k: str(v) for k, v in result.payable.items()},
        "freight": {k: str(v) for k, v in result.freight.items()},
    }
    return hashlib.sha256(json.dumps(basis, sort_keys=True).encode()).hexdigest()
