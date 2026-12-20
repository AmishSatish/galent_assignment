from app.ingestion.normalize import normalize_invoice_number
from app.ingestion.persistence import detectors as d


def test_po_and_gr_numbers_found_in_text():
    text = "Re: PO-2026-0102 and po 2026/0101; receipt GRN-2026-0201"
    assert d.find_po_numbers(text) == ["PO-2026-0101", "PO-2026-0102"]
    assert d.find_gr_numbers(text) == ["GRN-2026-0201"]


def test_invoice_numbers_found_and_normalised():
    found = d.find_invoice_numbers("Kindly pay invoice APX/INV/2026/0042 today. Also INV-778.")
    assert normalize_invoice_number("APX/INV/2026/0042") in found
    assert normalize_invoice_number("INV-778") in found


def test_bank_change_detected():
    assert d.bank_change_match("Please note our bank account has changed due to an audit")
    assert d.bank_change_match("kindly use the new IFSC for remittance")
    assert d.bank_change_match("Thanks for the delivery, see you next week") is None


def test_urgency_detected():
    assert d.urgency_match("remit immediately to avoid disruption")
    assert d.urgency_match("Regular monthly statement attached") is None


def test_lookalike_domains():
    known = {"apexsteel.example", "coastallube.example"}
    assert d.lookalike_of("apexsteel-co.example", known) == "apexsteel.example"
    assert d.lookalike_of("coastal-lube.example", known) == "coastallube.example"
    assert d.lookalike_of("apexsteel.example", known) is None
    assert d.lookalike_of("industrialweekly.example", known) is None


def test_mask_account():
    assert d.mask_account("50100234567890") == "…7890"
