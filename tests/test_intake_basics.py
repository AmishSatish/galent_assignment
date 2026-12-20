from app.ingestion.hashing import canonical_json, content_hash
from app.ingestion.normalize import normalize_invoice_number
from app.ingestion.splitter import INVALID_NUMBER_MARKER, parse_json_bytes, split_documents


# --- hashing ---------------------------------------------------------------------

def test_hash_ignores_key_order_and_formatting():
    a = {"b": 1, "a": {"y": "x", "z": [1, 2]}}
    b = {"a": {"z": [1, 2], "y": "x"}, "b": 1}
    assert content_hash(a, "EXTERNAL") == content_hash(b, "EXTERNAL")
    assert canonical_json({"s": "  padded  "}) == canonical_json({"s": "padded"})


def test_hash_differs_by_channel():
    doc = {"po_number": "PO-2026-0101"}
    assert content_hash(doc, "INTERNAL") != content_hash(doc, "EXTERNAL")


def test_hash_differs_by_content():
    assert content_hash({"total": 100}, "EXTERNAL") != content_hash({"total": 101}, "EXTERNAL")


# --- splitting -------------------------------------------------------------------

def test_split_forms():
    assert split_documents({"a": 1}) == [{"a": 1}]
    assert split_documents([{"a": 1}, {"b": 2}]) == [{"a": 1}, {"b": 2}]
    assert split_documents({"documents": [{"a": 1}, {"b": 2}]}) == [{"a": 1}, {"b": 2}]
    # "documents" alongside other keys is a single document, not an envelope
    assert split_documents({"documents": [1], "x": 1}) == [{"documents": [1], "x": 1}]


def test_parse_invalid_json_keeps_text():
    parsed = parse_json_bytes(b'{"a": 1,', "bad.json")
    assert parsed.error and "Invalid JSON" in parsed.error
    assert parsed.raw_text == '{"a": 1,'


def test_parse_nan_becomes_marker():
    parsed = parse_json_bytes(b'{"quantity": NaN}')
    assert parsed.documents == [{"quantity": {INVALID_NUMBER_MARKER: "NaN"}}]


def test_parse_handles_bom():
    assert parse_json_bytes('\ufeff{"a": 1}'.encode("utf-8")).documents == [{"a": 1}]


# --- invoice number normalisation ----------------------------------------------------

def test_invoice_number_variants_match():
    base = normalize_invoice_number("APX/INV/2026/0042")
    assert base == "APXINV202642"
    for variant in ["apx-inv-2026-42", " APX INV 2026 0042 ", "ＡＰＸ/INV/2026/0042", "APX/INV/2026/\u200b0042",
                    "АРХ/INV/2026/0042"]:  # last one uses Cyrillic look-alikes
        assert normalize_invoice_number(variant) == base, variant


def test_invoice_number_different_numbers_differ():
    assert normalize_invoice_number("INV-0042") != normalize_invoice_number("INV-0043")
