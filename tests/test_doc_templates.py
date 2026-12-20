"""The intake templates must be valid documents, and their references must resolve.

Templates are what people paste into the ERP intake screen, so a broken one fails in front of them.
"""


import pytest

from app.api.v1.templates import TEMPLATES_DIR, load_templates
from app.ingestion.classification.schema_matcher import match_external, validate_internal
from app.ingestion.persistence import detectors
from app.ingestion.guardrail.rules import run_layer_a
from app.schemas.documents import TYPE_PRIORITY
from tests.conftest import ERP_DIR, erp_documents

TIER_OF = {10: 1, 15: 2, 20: 3, 25: 3, 30: 4, 40: 4}
ERP = load_templates("INTERNAL")
EXT = load_templates("EXTERNAL")


def test_every_erp_template_file_is_listed():
    assert len(ERP) == len(list((TEMPLATES_DIR / "erp").glob("*.json"))) == 8
    assert len({t["id"] for t in ERP}) == len(ERP)


@pytest.mark.parametrize("t", ERP, ids=lambda t: t["id"])
def test_template_documents_pass_the_strict_erp_format(t):
    for i, doc in enumerate(t["documents"]):
        doc_type, instance, errors = validate_internal(doc)
        assert instance is not None, f"{t['id']} document {i}: {errors}"
        assert run_layer_a(doc, "INTERNAL").passed, f"{t['id']} document {i} trips the code checks"


@pytest.mark.parametrize("t", ERP, ids=lambda t: t["id"])
def test_template_metadata_matches_its_documents(t):
    for key in ("title", "description", "tier", "creates", "needs", "caveats", "documents"):
        assert t.get(key) not in (None, ""), f"{t['id']} has no {key}"
    types = {d["document_type"] for d in t["documents"]}
    assert types == set(t["creates"])
    # The tier shown on screen is the lowest tier of what the template creates.
    assert t["tier"] == min(TIER_OF[TYPE_PRIORITY[x]] for x in types)


def test_templates_resolve_in_order_on_the_eval_master_data():
    """Sent in order (1..8) after the eval ERP data, every reference a template names exists by then."""
    known: dict[str, set] = {"SUPPLIER": set(), "ITEM": set(), "USER": set(), "CONTRACT": set(), "PO": set()}
    key = {"SUPPLIER": "supplier_code", "ITEM": "sku", "USER": "email", "CONTRACT": "contract_number", "PO": "po_number"}
    for path in ERP_DIR.glob("*.json"):
        for d in erp_documents(path):
            if d["document_type"] in key:
                known[d["document_type"]].add(d[key[d["document_type"]]])
    for t in ERP:
        for n in t["needs"]:
            if n["must_exist"] in known:
                assert n["value"] in known[n["must_exist"]], f"{t['title']}: {n['field']}={n['value']} is not created earlier"
        for d in t["documents"]:
            if d["document_type"] in key:
                known[d["document_type"]].add(d[key[d["document_type"]]])


# --- external templates ------------------------------------------------------------------------


def test_every_external_template_file_is_listed():
    assert len(EXT) == len(list((TEMPLATES_DIR / "external").glob("*.json"))) == 5
    assert len({t["id"] for t in EXT}) == len(EXT)


@pytest.mark.parametrize("t", EXT, ids=lambda t: t["id"])
def test_external_template_matches_the_apps_own_format_without_flags(t):
    for key in ("title", "description", "group", "creates", "checks", "caveats", "documents"):
        assert t.get(key) not in (None, ""), f"{t['id']} has no {key}"
    for i, doc in enumerate(t["documents"]):
        m = match_external(doc)
        assert m.chosen_type == doc["document_type"] and m.instance is not None, f"{t['id']} document {i}: {m.attempts}"
        assert not m.removed_keys, f"{t['id']} document {i} has fields the app drops: {m.removed_keys}"
        a = run_layer_a(doc, "EXTERNAL")
        assert a.passed and not a.soft, f"{t['id']} document {i} raises code-check flags: {a.to_dict()}"
        if doc["document_type"] == "EMAIL":
            text = f"{doc['subject']}\n{doc['body']}"
            assert not detectors.bank_change_match(text) and not detectors.urgency_match(text)


def test_external_templates_point_at_the_erp_template_chain():
    """Invoices and emails refer to the records the ERP templates create (SUP-004, PO-2026-0104)."""
    erp_docs = [d for t in ERP for d in t["documents"]]
    po = next(d for d in erp_docs if d["document_type"] == "PO")
    gr = next(d for d in erp_docs if d["document_type"] == "GR")
    sup = next(d for d in erp_docs if d["document_type"] == "SUPPLIER")
    verified = {d["email"] for d in erp_docs if d["document_type"] == "SUPPLIER_CONTACT" and d.get("is_verified")}
    users = {d["email"] for path in ERP_DIR.glob("*.json") for d in erp_documents(path) if d["document_type"] == "USER"}
    invoices = {d["invoice_number"] for t in EXT for d in t["documents"] if d["document_type"] == "INVOICE"}
    for t in EXT:
        for d in t["documents"]:
            if d["document_type"] == "INVOICE":
                assert d["supplier_code"] == sup["supplier_code"] == po["supplier_code"] and d["po_number"] == po["po_number"]
                assert (d["bank_account"], d["ifsc_code"], d["supplier_tax_id"]) == (sup["bank_account"], sup["ifsc_code"], sup["tax_id"])
                line = d["lines"][0]
                assert line["quantity"] == gr["lines"][0]["received_quantity"] == po["lines"][0]["quantity"]
                assert line["unit_price"] == po["lines"][0]["unit_price"]
                assert d["subtotal"] == sum(l["line_amount"] for l in d["lines"])
                assert d["total_amount"] == d["subtotal"] + d["freight_amount"] + d["tax_amount"]
                if d.get("original_invoice_number"):
                    assert d["original_invoice_number"] in invoices
            else:
                assert d["from"] in verified | users
                assert po["po_number"] in d["subject"] + d["body"]
