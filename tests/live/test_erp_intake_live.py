"""End-to-end checks of the ERP intake against a running app. No LLM calls: the ERP channel never uses one.

Skipped unless LIVE_API_URL is set. From the repo root:

    docker compose exec -e LIVE_API_URL=http://localhost:8000 api python -m pytest -q tests/live

It writes to the database, using codes unique to each run (prefix LIVE-<random>). The template test
creates the template chain (SUP-004, CTR-2026-004, PO-2026-0104 ...) once; reruns see exact copies.
Expects the eval master data (eval/datasets/orvane25/erp) to be loaded first.
"""

import json
import os
import time
import uuid

import httpx
import pytest

from app.api.v1.templates import load_templates

URL = os.getenv("LIVE_API_URL")
pytestmark = pytest.mark.skipif(not URL, reason="set LIVE_API_URL to run against a live app")
FINAL = {"PROCESSED", "FAILED", "REJECTED", "REVIEW_REQUIRED", "IRRELEVANT"}
RUN = uuid.uuid4().hex[:5].upper()


def send(docs: list[dict], name: str = "live.json", timeout: float = 60) -> tuple[dict, list[dict], float]:
    """Post one upload to the ERP intake and wait for every record in it. Returns (intake result, records, seconds)."""
    start = time.monotonic()
    with httpx.Client(base_url=URL, timeout=30) as c:
        r = c.post("/api/v1/internal/intake/json", content=json.dumps(docs),
                   headers={"Content-Type": "application/json", "X-Filename": name})
        r.raise_for_status()
        result = r.json()
        while True:
            b = c.get(f"/api/v1/intake/batches/{result['batch_id']}").json()
            if all(x["processing_status"] in FINAL for x in b["records"]):
                return result, b["records"], time.monotonic() - start
            if time.monotonic() - start > timeout:
                pytest.fail(f"batch not finished after {timeout}s: {[x['processing_status'] for x in b['records']]}")
            time.sleep(0.5)


def by_type(records: list[dict]) -> dict[str, dict]:
    return {r["record_type"]: r for r in records}


def supplier(code: str) -> dict:
    return {"document_type": "SUPPLIER", "supplier_code": code, "supplier_name": f"Live Test Supplier {code}",
            "tax_id": f"29LIVE{RUN}1Z5", "bank_account": "10203040506070", "ifsc_code": "HDFC0009999",
            "beneficiary_name": f"Live Test Supplier {code}", "payment_terms_days": 30}


def item(sku: str) -> dict:
    return {"document_type": "ITEM", "sku": sku, "item_name": "Live test washer", "base_uom": "EA"}


def po(number: str, sup: str, sku: str, buyer: str = "ananya.rao@orvane.example") -> dict:
    return {"document_type": "PO", "po_number": number, "supplier_code": sup, "buyer_email": buyer,
            "order_date": "2026-12-10", "currency": "INR", "total_amount": 1180, "payment_terms_days": 30,
            "lines": [{"line_number": 1, "sku": sku, "quantity": 100, "uom": "EA", "unit_price": 10,
                       "tax_rate": 18, "line_amount": 1000}]}


def test_po_for_unknown_supplier_fails_at_once():
    _, recs, secs = send([po(f"PO-LIVE-{RUN}-1", f"LIVE-{RUN}-NOSUP", "FST-M12-BOLT")])
    r = recs[0]
    assert r["processing_status"] == "FAILED", r
    assert "not in the ERP data" in r["processing_remarks"] and "template: New supplier" in r["processing_remarks"]
    assert secs < 15, f"took {secs:.1f}s; a missing parent must not wait"


def test_parents_in_the_same_upload_are_stored_first():
    sup, sku = f"LIVE-{RUN}-SUP", f"LIVE-{RUN}-WSH"
    # Children listed before their parents on purpose: the app orders them.
    _, recs, _ = send([po(f"PO-LIVE-{RUN}-2", sup, sku), item(sku), supplier(sup)])
    assert {r["processing_status"] for r in recs} == {"PROCESSED"}, [(r["record_type"], r["processing_remarks"]) for r in recs]


def test_goods_receipt_for_unknown_po_fails_at_once():
    _, recs, _ = send([{"document_type": "GR", "gr_number": f"GRN-LIVE-{RUN}-1", "po_number": f"PO-LIVE-{RUN}-NONE",
                        "receipt_date": "2026-12-12", "lines": [{"po_line_number": 1, "received_quantity": 1, "uom": "EA"}]}])
    assert recs[0]["processing_status"] == "FAILED"
    assert "template: Purchase order" in recs[0]["processing_remarks"]


def test_po_with_unknown_buyer_fails():
    _, recs, _ = send([po(f"PO-LIVE-{RUN}-3", "SUP-101", "FST-M12-BOLT", buyer=f"nobody-{RUN.lower()}@orvane.example")])
    assert recs[0]["processing_status"] == "FAILED"
    assert "buyer" in recs[0]["processing_remarks"] and "template: New user" in recs[0]["processing_remarks"]


def test_amendment_for_item_not_on_contract_fails():
    _, recs, _ = send([{"document_type": "CONTRACT_AMENDMENT", "contract_number": "CTR-2026-101", "sku": "STL-TMT-12",
                        "revised_unit_price": 1, "effective_from": "2027-01-01", "reason": f"live test {RUN}",
                        "approved_by_email": "ananya.rao@orvane.example", "approved_at": "2026-12-15T10:00:00+05:30"}])
    assert recs[0]["processing_status"] == "FAILED"
    assert "has no line for item" in recs[0]["processing_remarks"]


def test_unknown_field_is_rejected_by_the_strict_format():
    doc = {**item(f"LIVE-{RUN}-X"), "colour": "blue"}
    _, recs, _ = send([doc])
    assert recs[0]["processing_status"] == "FAILED" and "colour" in recs[0]["processing_remarks"]


def test_templates_in_order_all_succeed():
    """Each template sent as-is, one upload each, in the order the screen lists them."""
    for t in load_templates("INTERNAL"):
        result, recs, _ = send(t["documents"], name=f"{t['id']}.json")
        statuses = [d["status"] for f in result["files"] for d in f["documents"]]
        if statuses and all(s == "DUPLICATE" for s in statuses):
            continue                                  # already sent by an earlier run
        assert {r["processing_status"] for r in recs} == {"PROCESSED"}, \
            (t["id"], [(r["record_type"], r["processing_status"], r["processing_remarks"]) for r in recs])


def test_recent_uploads_list_counts_outcomes_and_copies():
    sup = f"LIVE-{RUN}-LST"
    docs = [supplier(sup), po(f"PO-LIVE-{RUN}-9", f"LIVE-{RUN}-MISSING", "FST-M12-BOLT")]
    result, _, _ = send(docs, name="list-check.json")
    again, _, _ = send(docs[:1], name="list-copy.json")          # exact copy of the supplier
    with httpx.Client(base_url=URL, timeout=30) as c:
        batches = {b["batch_id"]: b for b in c.get("/api/v1/intake/batches?channel=INTERNAL&limit=20").json()["batches"]}
        copies = c.get(f"/api/v1/intake/batches/{again['batch_id']}").json()["copies"]
    first = batches[result["batch_id"]]
    assert (first["documents"], first["processed"], first["failed"], first["waiting"]) == (2, 1, 1, 0)
    assert first["files"] == ["list-check.json"]
    second = batches[again["batch_id"]]
    assert (second["documents"], second["copies"]) == (0, 1)
    assert copies[0]["record_type"] == "SUPPLIER" and copies[0]["filename"] == "list-copy.json"
