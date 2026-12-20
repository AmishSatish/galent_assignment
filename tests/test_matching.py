"""Deterministic match engine: every check on hand-built facts (no database, no LLM)."""

import uuid
from datetime import date
from decimal import Decimal as D

import pytest

from app.agent.policy import allowed_actions
from app.matching.checks import (
    AGREED_PRICE, AWAITING_RECEIPT, CLEAN, EXCEPTIONS, FULL_INVOICE, RECEIVED_QUANTITY,
    RECEIVED_QUANTITY_AT_AGREED_PRICE, run_checks,
)
from app.matching.facts import (
    AmendmentFacts, InvoiceFacts, InvoiceLineFacts, OriginalInvoiceFacts, POFacts, POLineFacts, ReceiptLineFacts,
    SignalFacts, Snapshot, SupplierFacts,
)

SUP = uuid.uuid4()
PO = uuid.uuid4()
ITEM = uuid.uuid4()
POL = uuid.uuid4()
CL = uuid.uuid4()
RULES = {"PRICE_TOLERANCE": {"params": {"max_pct": 2, "max_amount": 2000}, "version": 1, "rule_id": uuid.uuid4()},
         "QUANTITY_TOLERANCE": {"params": {"max_pct": 0}, "version": 1, "rule_id": uuid.uuid4()},
         "FREIGHT_APPROVAL": {"params": {}, "version": 1, "rule_id": uuid.uuid4()}}


def snap(*, qty=D(2000), price=D("12.50"), uom="EA", received=D(2000), gr_uom="EA", freight=D(0), po_freight=D(0),
         tax_rate=D(18), po_tax=D(18), bank="40210098765432", tax_id="36DECFA4321K1Z9", supplier=True, po=True,
         signals=(), amendments=(), allocated=D(0), original=None, factors=None, sku="FST-BLT-10",
         gr_status="POSTED", inv_date=date(2026, 12, 19), line_amount=None, total=None, currency="INR") -> Snapshot:
    line_amount = line_amount if line_amount is not None else (qty * price).quantize(D("0.01"))
    tax = (line_amount * tax_rate / 100).quantize(D("0.01"))
    total = total if total is not None else line_amount + tax + freight
    inv = InvoiceFacts(
        invoice_id=uuid.uuid4(), invoice_number="DF/INV/2026/0412", invoice_date=inv_date, currency=currency,
        subtotal=line_amount, freight_amount=freight, tax_amount=tax, total_amount=total, payment_terms_days=30,
        status="RECEIVED", supplier_id=SUP if supplier else None, reported_supplier_code="SUP-004",
        reported_supplier_name="Deccan Fasteners Pvt Ltd", reported_tax_id=tax_id, reported_bank_account=bank,
        reported_ifsc_code="UTIB0002468", po_id=PO if po else None, reported_po_number="PO-2026-0104",
        original_invoice_id=original.invoice_id if original else None,
        lines=[InvoiceLineFacts(invoice_line_id=uuid.uuid4(), line_number=1, po_line_id=POL if po else None,
                                reported_po_line_number=1, sku=sku, description="Hex bolt", quantity=qty, uom=uom,
                                unit_price=price, tax_rate=tax_rate, line_amount=line_amount)])
    return Snapshot(
        invoice=inv,
        supplier=SupplierFacts(SUP, "SUP-004", "Deccan Fasteners Pvt Ltd", "ACTIVE", "36DECFA4321K1Z9",
                               "40210098765432", "UTIB0002468") if supplier else None,
        po=POFacts(PO, "PO-2026-0104", SUP, "arjun.mehta@orvane.example", date(2026, 12, 1), "INR", po_freight, 30, "OPEN",
                   {POL: POLineFacts(POL, 1, ITEM, "FST-BLT-10", "EA", D(2000), "EA", D("12.50"), po_tax, CL)}) if po else None,
        receipts=[ReceiptLineFacts(uuid.uuid4(), "GRN-2026-0210", date(2026, 12, 18), gr_status, POL, received, gr_uom)]
        if received else [],
        allocated_base={POL: allocated} if allocated else {},
        amendments=list(amendments),
        factors=factors if factors is not None else {(ITEM, "BOX"): D(100)},
        rules=RULES, signals=list(signals), original=original, today=date(2026, 12, 20),
    )


def codes(result, passed=False):
    return {c.code for c in result.checks if c.passed == passed and (passed or c.severity == "BLOCK")}


def test_clean_three_way_match():
    r = run_checks(snap())
    assert r.outcome == CLEAN, [c.message for c in r.exceptions]
    assert r.payable[FULL_INVOICE] == D("29500.00")
    assert r.max_payable == D("29500.00")
    assert r.fingerprint and len(r.fingerprint) == 64


def test_unit_conversion_box_to_each_is_clean():
    # 20 BOX of 100 at 1250/BOX == 2000 EA at 12.50
    r = run_checks(snap(qty=D(20), price=D(1250), uom="BOX"))
    assert r.outcome == CLEAN, [c.message for c in r.exceptions]
    assert r.lines[0].qty_base == D(2000)


def test_missing_unit_conversion_is_an_exception():
    r = run_checks(snap(qty=D(20), price=D(1250), uom="CTN"))
    assert "UOM_CONVERTIBLE" in r.failed_codes()


def test_goods_receipt_in_other_unit_is_converted():
    r = run_checks(snap(received=D(20), gr_uom="BOX"))
    assert r.outcome == CLEAN


def test_short_delivery_is_exception_with_received_only_option():
    r = run_checks(snap(received=D(1500)))
    assert r.outcome == EXCEPTIONS
    assert "QUANTITY_RECEIVED" in r.failed_codes()
    assert r.payable[RECEIVED_QUANTITY] == D("22125.00")   # 1500 × 12.50 = 18750 + 18% tax
    assert r.max_payable == D("22125.00")
    assert "APPROVE_FULL" not in allowed_actions(r)
    assert "APPROVE_PARTIAL" in allowed_actions(r)


def test_nothing_received_waits_for_receipt():
    r = run_checks(snap(received=D(0)))
    assert r.outcome == AWAITING_RECEIPT


def test_unposted_receipt_does_not_count():
    r = run_checks(snap(gr_status="PENDING_INSPECTION"))
    assert r.outcome == AWAITING_RECEIPT


def test_quantity_already_paid_on_another_invoice():
    r = run_checks(snap(allocated=D(2000)))
    assert r.outcome == EXCEPTIONS
    assert r.lines[0].available_base == 0
    assert "REJECT_DUPLICATE" in allowed_actions(r)


def test_price_within_tolerance_is_accepted():
    # 12.60 vs 12.50 on 2000 = 200 overcharge; allowed = min(2% of 25000 = 500, 2000) = 500
    r = run_checks(snap(price=D("12.60")))
    assert r.outcome == CLEAN
    assert r.price["within_tolerance"] is True
    assert r.payable[FULL_INVOICE] <= r.max_payable + 1


def test_price_tolerance_uses_the_lower_of_pct_and_amount():
    # Big order: 200,000 EA at +0.02 = 4,000 overcharge; 2% would be 50,000 but the cap is 2,000
    s = snap(qty=D(200000), received=D(200000), price=D("12.52"))
    s.po.lines[POL].quantity = D(200000)
    r = run_checks(s)
    assert r.price["allowed"] == D("2000.00")
    assert "PRICE_TOLERANCE" in r.failed_codes()


def test_price_above_tolerance_offers_agreed_price():
    r = run_checks(snap(price=D(13)))   # +0.50 × 2000 = 1000 > 500
    assert "PRICE_TOLERANCE" in r.failed_codes()
    assert r.payable[AGREED_PRICE] == D("29500.00")
    assert r.payable[FULL_INVOICE] == D("30680.00")


def test_price_rise_explained_by_contract_amendment_is_clean():
    am = AmendmentFacts(uuid.uuid4(), CL, "CTR-2026-004", D("13.00"), "EA", date(2026, 12, 1), None, "APPROVED",
                        "arjun.mehta@orvane.example", "Steel surcharge")
    r = run_checks(snap(price=D(13), amendments=[am]))
    assert r.outcome == CLEAN, [c.message for c in r.exceptions]
    price_check = next(c for c in r.checks if c.code == "UNIT_PRICE")
    assert "amendment" in price_check.message


def test_amendment_not_yet_effective_does_not_count():
    am = AmendmentFacts(uuid.uuid4(), CL, "CTR-2026-004", D("13.00"), "EA", date(2027, 1, 1), None, "APPROVED",
                        "arjun.mehta@orvane.example", "From next year")
    r = run_checks(snap(price=D(13), amendments=[am]))
    assert "PRICE_TOLERANCE" in r.failed_codes()


def test_pending_amendment_does_not_count():
    am = AmendmentFacts(uuid.uuid4(), CL, "CTR-2026-004", D("13.00"), "EA", date(2026, 12, 1), None, "PENDING",
                        "arjun.mehta@orvane.example", "Not approved")
    r = run_checks(snap(price=D(13), amendments=[am]))
    assert "PRICE_TOLERANCE" in r.failed_codes()


def test_freight_not_on_po():
    r = run_checks(snap(freight=D(1500)))
    assert "FREIGHT" in r.failed_codes()
    assert r.freight["uncovered"] == D(1500)
    assert r.max_payable == D("29500.00")       # freight excluded until a written approval is verified


def test_freight_on_po_is_fine():
    r = run_checks(snap(freight=D(1500), po_freight=D(1500)))
    assert r.outcome == CLEAN


def test_bank_mismatch_routes_to_supplier_master_only():
    r = run_checks(snap(bank="99990000111122"))
    assert "BANK_MATCHES_MASTER" in r.failed_codes()
    assert set(allowed_actions(r)) == {"ROUTE_SUPPLIER_MASTER", "NEEDS_HUMAN"}
    bank = next(c for c in r.checks if c.code == "BANK_MATCHES_MASTER")
    assert "99990000111122" not in str(bank.actual)     # masked


def test_tax_id_mismatch():
    r = run_checks(snap(tax_id="29XXXXX0000X1Z1"))
    assert "TAX_ID_MATCHES_MASTER" in r.failed_codes()


def test_unknown_supplier_and_missing_po():
    r = run_checks(snap(supplier=False, po=False))
    assert {"SUPPLIER_KNOWN", "PO_FOUND", "LINE_ON_PO"} <= r.failed_codes()


def test_arithmetic_errors():
    r = run_checks(snap(line_amount=D("25500.00")))
    assert {"LINE_AMOUNT"} <= r.failed_codes()
    r = run_checks(snap(total=D("29999.00")))
    assert "TOTAL" in r.failed_codes()


def test_tax_rate_differs_from_po():
    r = run_checks(snap(tax_rate=D(28)))
    assert "TAX_RATE_MATCHES_PO" in r.failed_codes()


def test_currency_mismatch():
    r = run_checks(snap(currency="USD"))
    assert "CURRENCY_MATCHES_PO" in r.failed_codes()


def test_invoice_dated_in_future():
    r = run_checks(snap(inv_date=date(2027, 1, 5)))
    assert "INVOICE_DATE_VALID" in r.failed_codes()


def test_high_signal_blocks_payment_actions():
    sig = SignalFacts(uuid.uuid4(), "POSSIBLE_DUPLICATE_INVOICE", "HIGH", "Same number as an earlier invoice")
    r = run_checks(snap(signals=[sig]))
    assert "RISK_SIGNALS" in r.failed_codes()
    acts = allowed_actions(r)
    assert "APPROVE_FULL" not in acts and "APPROVE_PARTIAL" not in acts
    assert "REJECT_DUPLICATE" in acts


def test_corrected_invoice_whose_original_was_paid():
    orig = OriginalInvoiceFacts(uuid.uuid4(), "DF/INV/2026/0412", "APPROVED")
    r = run_checks(snap(original=orig))
    assert "ORIGINAL_INVOICE" in r.failed_codes()
    orig.status = "AWAITING_APPROVAL"
    assert run_checks(snap(original=orig)).outcome == CLEAN


def test_sku_fallback_is_a_suggestion_warning():
    s = snap()
    s.invoice.lines[0].po_line_id = None
    r = run_checks(s)
    line = next(c for c in r.checks if c.code == "LINE_ON_PO")
    assert line.passed and line.severity == "WARN" and "suggestion" in line.message


def test_fingerprint_changes_when_receipts_change():
    a = run_checks(snap(received=D(1500)))
    b = run_checks(snap(received=D(1600)))
    assert a.fingerprint != b.fingerprint
    same = snap()
    assert run_checks(same).fingerprint == run_checks(same).fingerprint


@pytest.mark.parametrize("basis", [RECEIVED_QUANTITY, RECEIVED_QUANTITY_AT_AGREED_PRICE])
def test_received_bases_never_exceed_received(basis):
    r = run_checks(snap(received=D(500), price=D(13)))
    assert r.payable[basis] <= D("500") * D(13) * D("1.18") + 1
