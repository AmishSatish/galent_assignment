"""PO candidate ranking for invoices with no PO number (or an unknown one): pure, no database."""

from datetime import date
from decimal import Decimal as D
from uuid import uuid4

from app.matching.po_candidates import (
    InvLine, POLineRow, PORow, numbers, numbers_agree, po_number_similarity, rank,
)

SUP, OTHER = uuid4(), uuid4()
ROD12, ROD16, BOLT = uuid4(), uuid4(), uuid4()
BASE = {ROD12: "KG", ROD16: "KG", BOLT: "EA"}
FACTORS = {(BOLT, "BOX"): D("100")}           # 1 BOX = 100 EA


def pl(item, sku, text, qty, uom, price, n=1, sims=None):
    return POLineRow(uuid4(), n, item, sku, text, D(qty), uom, D(price), similarity=sims or {})


def po(number, lines, supplier=SUP, status="OPEN", day=1, currency="INR", total="0", nsim=0.0):
    return PORow(uuid4(), number, supplier, "SUP-001", status, date(2026, 11, day), currency, D(total), nsim, lines)


def run(inv_lines, pos, reported=None, total="0"):
    return rank(inv_lines, invoice_date=date(2026, 12, 1), currency="INR", total=D(total), supplier_id=SUP,
                reported_po=reported, pos=pos, base=BASE, factors=FACTORS)


def test_numbers_must_agree():
    assert numbers("TMT bar 12mm Fe500") == {"12", "500"}
    assert numbers("plate 5.0 mm") == {"5"}
    assert numbers_agree("TMT bar 12mm", "TMT rod 12 mm Fe500D")
    assert not numbers_agree("TMT bar 16mm", "TMT rod 12 mm Fe500D")
    assert numbers_agree("steel rod", "Steel rod 12 mm")          # no numbers on the invoice: nothing to disagree with


def test_po_number_typos():
    assert po_number_similarity("PO-2026-0140", "PO-2026-0104") == 0.9   # swapped digits: one edit
    assert po_number_similarity("P0 2026 0104", "PO-2026-0104") == 1.0   # letter O / zero, spacing
    assert po_number_similarity("PO-2026-0140", "PO-2026-0101") < 0.9


def test_sku_match_is_strong_and_unique():
    good = po("PO-A", [pl(ROD12, "ROD-12", "TMT rod 12 mm", "1000", "KG", "62")])
    other = po("PO-B", [pl(BOLT, "BLT-10", "Hex bolt M10", "500", "EA", "4")])
    r = run([InvLine(1, "ROD-12", None, D("400"), "KG", D("62"))], [other, good])
    assert r["candidates"][0]["po_number"] == "PO-A"
    assert r["strength"] == "STRONG"
    assert [c["po_number"] for c in r["candidates"]] == ["PO-A"]     # a PO with nothing matching is dropped
    assert r["candidates"][0]["lines"][0]["how"] == "SKU"


def test_description_only_rejects_wrong_size():
    a = po("PO-12", [pl(ROD12, "ROD-12", "TMT rod 12 mm Fe500D", "1000", "KG", "62", sims={1: 0.5})])
    b = po("PO-16", [pl(ROD16, "ROD-16", "TMT rod 16 mm Fe500D", "1000", "KG", "62", sims={1: 0.5})])
    r = run([InvLine(1, None, "TMT bar 12mm", D("400"), "KG", D("62"))], [b, a])
    assert [c["po_number"] for c in r["candidates"]] == ["PO-12"]
    assert r["candidates"][0]["lines"][0]["how"] == "description"


def test_two_equal_pos_are_only_possible():
    lines = lambda: [pl(ROD12, "ROD-12", "TMT rod 12 mm", "1000", "KG", "62")]
    r = run([InvLine(1, "ROD-12", None, D("400"), "KG", D("62"))], [po("PO-A", lines()), po("PO-B", lines(), day=2)])
    assert len(r["candidates"]) == 2 and r["strength"] == "POSSIBLE"


def test_price_quantity_units_and_supplier_lower_the_score():
    exact = po("PO-OK", [pl(BOLT, "BLT-10", "Hex bolt", "1000", "EA", "4")])
    pricey = po("PO-PRICE", [pl(BOLT, "BLT-10", "Hex bolt", "1000", "EA", "5")])        # invoice 25% under
    small = po("PO-SMALL", [pl(BOLT, "BLT-10", "Hex bolt", "100", "EA", "4")])          # 300 EA > 100 ordered
    foreign = po("PO-OTHER", [pl(BOLT, "BLT-10", "Hex bolt", "1000", "EA", "4")], supplier=OTHER)
    r = run([InvLine(1, "BLT-10", None, D("3"), "BOX", D("400"))], [foreign, small, pricey, exact])  # 3 BOX = 300 EA at 4/EA
    order = [c["po_number"] for c in r["candidates"]]
    assert order[0] == "PO-OK"
    assert order.index("PO-OTHER") == len(order) - 1
    ok = r["candidates"][0]["lines"][0]
    assert ok["price_diff_pct"] == 0.0 and ok["qty_fits"] is True


def test_typo_in_po_number_breaks_a_tie():
    lines = lambda: [pl(ROD12, "ROD-12", "TMT rod 12 mm", "1000", "KG", "62")]
    near = po("PO-2026-0104", lines(), nsim=po_number_similarity("PO-2026-0104", "PO-2026-0140"))
    far = po("PO-2026-0177", lines(), nsim=po_number_similarity("PO-2026-0177", "PO-2026-0140"))
    r = run([InvLine(1, "ROD-12", None, D("400"), "KG", D("62"))], [far, near], reported="PO-2026-0140")
    assert r["candidates"][0]["po_number"] == "PO-2026-0104"
    assert any("close to" in x for x in r["candidates"][0]["reasons"])


def test_closed_or_later_po_ranks_below():
    lines = lambda: [pl(ROD12, "ROD-12", "TMT rod 12 mm", "1000", "KG", "62")]
    r = run([InvLine(1, "ROD-12", None, D("400"), "KG", D("62"))],
            [po("PO-CLOSED", lines(), status="CLOSED"), po("PO-OPEN", lines())])
    assert r["candidates"][0]["po_number"] == "PO-OPEN"


def test_po_already_billed_in_full_ranks_below():
    billed = po("PO-BILLED", [pl(ROD12, "ROD-12", "TMT rod 12 mm", "1000", "KG", "62")])
    billed.lines[0].invoiced_base = D("1000")
    fresh = po("PO-FRESH", [pl(ROD12, "ROD-12", "TMT rod 12 mm", "1000", "KG", "62")])
    r = run([InvLine(1, "ROD-12", None, D("400"), "KG", D("62"))], [billed, fresh])
    assert [c["po_number"] for c in r["candidates"]] == ["PO-FRESH", "PO-BILLED"]
    assert r["strength"] == "STRONG"
    assert r["candidates"][1]["lines"][0]["qty_left"] == 0.0
