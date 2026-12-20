"""End-to-end invoice flow against a running app: match, proposal, reviewer actions, approval.

No LLM calls. ERP data goes through the ERP intake (no LLM there). Invoices are written straight
to the database as if the external intake had already passed them, because the external intake
always calls the guardrail model. Tests that would start the agent are skipped if it is turned on.

    docker compose exec -e LIVE_API_URL=http://localhost:8000 api python -m pytest -q tests/live
"""

import asyncio
import hashlib
import time
import uuid
from datetime import date
from decimal import Decimal

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings
from app.ingestion.normalize import normalize_invoice_number
from app.models import IncomingRecord, Invoice, InvoiceLine, PurchaseOrder, PurchaseOrderLine, Supplier
from tests.live.test_erp_intake_live import URL, item, send, supplier

pytestmark = pytest.mark.skipif(not URL, reason="set LIVE_API_URL to run against a live app")
RUN = uuid.uuid4().hex[:5].upper()
SUP, SKU = f"LIVE-{RUN}-IS", f"LIVE-{RUN}-BLT"
REVIEWER = {"reviewer": "Live Test", "note": "automated live test"}


def po_doc(number: str, qty=100, price=10, freight=0) -> dict:
    amount = qty * price
    return {"document_type": "PO", "po_number": number, "supplier_code": SUP, "buyer_email": "ananya.rao@orvane.example",
            "order_date": "2026-12-10", "currency": "INR", "freight_amount": freight,
            "total_amount": amount * 1.18 + freight, "payment_terms_days": 30,
            "lines": [{"line_number": 1, "sku": SKU, "quantity": qty, "uom": "EA", "unit_price": price,
                       "tax_rate": 18, "line_amount": amount}]}


def gr_doc(number: str, po: str, qty) -> dict:
    return {"document_type": "GR", "gr_number": number, "po_number": po, "receipt_date": "2026-12-15",
            "status": "POSTED", "lines": [{"po_line_number": 1, "received_quantity": qty, "rejected_quantity": 0,
                                           "returned_quantity": 0, "uom": "EA"}]}


@pytest.fixture(scope="module", autouse=True)
def erp_data():
    contact = {"document_type": "SUPPLIER_CONTACT", "supplier_code": SUP, "contact_name": "Live Contact",
               "email": f"ap-{RUN.lower()}@live-supplier.example", "phone": "+91 80 0000 0000",
               "is_verified": True, "is_active": True}
    _, recs, _ = send([supplier(SUP), contact, item(SKU)])
    assert {r["processing_status"] for r in recs} == {"PROCESSED"}, recs


def agent_on() -> bool:
    with httpx.Client(base_url=URL, timeout=30) as c:
        cases = c.get("/api/v1/invoice-cases").json()["cases"]
        if not cases:
            return settings.agent_enabled
        return c.get(f"/api/v1/invoice-cases/{cases[0]['invoice_id']}").json()["agent_enabled"]


async def _insert_invoice(number: str, po_number: str | None, qty, price, freight=0, bank=None, *, link=True,
                          sku: str | None = SKU, description="Live test bolt") -> str:
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as s:
            from sqlalchemy import select
            sup = (await s.execute(select(Supplier).where(Supplier.supplier_code == SUP))).scalar_one()
            po = pl = None
            if link:
                po = (await s.execute(select(PurchaseOrder).where(PurchaseOrder.po_number == po_number))).scalar_one()
                pl = (await s.execute(select(PurchaseOrderLine).where(PurchaseOrderLine.po_id == po.po_id))).scalars().first()
            qty, price, freight = Decimal(str(qty)), Decimal(str(price)), Decimal(str(freight))
            amount = (qty * price).quantize(Decimal("0.01"))
            tax = (amount * Decimal("0.18")).quantize(Decimal("0.01"))
            # A complete invoice, as a supplier would send it, so the Document tab shows a real document.
            payload = {
                "document_type": "INVOICE", "invoice_number": number, "invoice_date": "2026-12-19",
                "supplier_code": SUP, "supplier_name": sup.supplier_name, "supplier_tax_id": sup.tax_id,
                "bank_account": bank or sup.bank_account, "ifsc_code": sup.ifsc_code, "po_number": po_number,
                "currency": "INR", "payment_terms_days": 30,
                "lines": [{"line_number": 1, "po_line_number": 1 if pl else None, "sku": sku, "description": description,
                           "quantity": str(qty), "uom": "EA", "unit_price": str(price), "tax_rate": "18",
                           "line_amount": str(amount)}],
                "subtotal": str(amount), "freight_amount": str(freight), "tax_amount": str(tax),
                "total_amount": str(amount + tax + freight), "live_test": RUN,
            }
            rec = IncomingRecord(raw_payload=payload, record_type="INVOICE", guardrail_status="PASSED",
                                 processing_status="PROCESSED", content_hash=hashlib.sha256(number.encode()).hexdigest(),
                                 source_channel="EXTERNAL", trace_id=f"live-{uuid.uuid4().hex[:12]}",
                                 source_filename="live-invoice.json", processing_remarks="Inserted by the live test")
            s.add(rec)
            await s.flush()
            inv = Invoice(invoice_number=number, invoice_number_normalized=normalize_invoice_number(number),
                          reported_po_number=po_number, po_id=po.po_id if po else None, supplier_id=sup.supplier_id,
                          reported_supplier_code=SUP, reported_supplier_name=sup.supplier_name,
                          reported_tax_id=sup.tax_id, reported_bank_account=bank or sup.bank_account, reported_ifsc_code=sup.ifsc_code,
                          invoice_date=date(2026, 12, 19), currency="INR",
                          subtotal=amount, freight_amount=freight, tax_amount=tax, total_amount=amount + tax + freight,
                          payment_terms_days=30, status="RECEIVED", processing_status="PENDING",
                          source_record_id=rec.record_id, version=1, trace_id=rec.trace_id)
            s.add(inv)
            await s.flush()
            s.add(InvoiceLine(invoice_id=inv.invoice_id, line_number=1, po_line_id=pl.po_line_id if pl else None,
                              reported_po_line_number=1 if pl else None, reported_sku=sku, reported_description=description,
                              quantity=qty, uom="EA", unit_price=price, tax_rate=Decimal(18), line_amount=amount))
            await s.commit()
            return str(inv.invoice_id)
    finally:
        await engine.dispose()


def new_invoice(po_number: str | None, qty=100, price=10, freight=0, bank=None, **kw) -> str:
    number = f"LIVE/{RUN}/{uuid.uuid4().hex[:6].upper()}"
    return asyncio.run(_insert_invoice(number, po_number, qty, price, freight, bank, **kw))


def case(invoice_id: str, *, settled=("DONE", "WAITING", "FAILED"), timeout=30) -> dict:
    start = time.monotonic()
    with httpx.Client(base_url=URL, timeout=30) as c:
        while True:
            d = c.get(f"/api/v1/invoice-cases/{invoice_id}").json()
            if d["invoice"]["processing_status"] in settled:
                return d
            if time.monotonic() - start > timeout:
                pytest.fail(f"invoice not processed after {timeout}s: {d['invoice']['processing_status']}")
            time.sleep(0.5)


def post(invoice_id: str, action: str, body: dict) -> httpx.Response:
    with httpx.Client(base_url=URL, timeout=30) as c:
        return c.post(f"/api/v1/invoice-cases/{invoice_id}/{action}", json={**REVIEWER, **body})


def test_clean_three_way_match_is_proposed_then_approved_by_a_person():
    po = f"PO-LIVE-{RUN}-A"
    send([po_doc(po), gr_doc(f"GRN-LIVE-{RUN}-A", po, 100)])
    inv = new_invoice(po)
    d = case(inv)
    assert d["invoice"]["match_status"] == "CLEAN", d["match"]["checks"]
    assert d["invoice"]["status"] == "AWAITING_APPROVAL"          # never paid without a person
    dec = d["decision"]
    assert dec["label"] == "THREE_WAY_MATCH" and dec["decided_by"] == "CODE" and dec["approvable"]

    tampered = post(inv, "approve", {"decision_id": dec["decision_id"], "payload_hash": "0" * 64})
    assert tampered.status_code == 409

    r = post(inv, "approve", {"decision_id": dec["decision_id"], "payload_hash": dec["payload_hash"]})
    assert r.status_code == 200, r.text
    after = r.json()
    assert after["invoice"]["status"] == "APPROVED"
    assert Decimal(after["invoice"]["approved_amount"]) == Decimal("1180.00")
    assert sum(Decimal(a["base_quantity"]) for a in after["allocations"]) == 100
    assert after["approvals"][0]["approver_name"] == "Live Test"

    again = post(inv, "approve", {"decision_id": dec["decision_id"], "payload_hash": dec["payload_hash"]})
    assert again.status_code == 409                                 # decided once only


def test_second_invoice_for_the_same_goods_is_an_exception():
    if agent_on():
        pytest.skip("the agent is on: this would spend API credit")
    po = f"PO-LIVE-{RUN}-B"
    send([po_doc(po), gr_doc(f"GRN-LIVE-{RUN}-B", po, 100)])
    first = new_invoice(po)
    d = case(first)
    post(first, "approve", {"decision_id": d["decision"]["decision_id"], "payload_hash": d["decision"]["payload_hash"]})

    second = new_invoice(po)
    d2 = case(second)
    assert d2["invoice"]["match_status"] == "EXCEPTIONS"
    assert "QUANTITY_RECEIVED" in {e["check_code"] for e in d2["exceptions"]}
    dec = d2["decision"]
    assert dec["label"] == "NEEDS_PERSON" and not dec["approvable"]
    assert post(second, "approve", {"decision_id": dec["decision_id"], "payload_hash": dec["payload_hash"]}).status_code == 409

    # the other reviewer actions
    r = post(second, "email", {"to": "SUPPLIER", "subject": "Invoice billed twice",
                               "body": "This invoice bills goods already invoiced. Please send a credit note."})
    assert r.status_code == 200, r.text
    assert r.json()["emails"][0]["recipient_email"] == f"ap-{RUN.lower()}@live-supplier.example"
    r = post(second, "route", {"to": "BUYER"})
    assert r.status_code == 200 and r.json()["invoice"]["routed_to"] == "BUYER"
    r = post(second, "reject", {"decision_id": dec["decision_id"]})
    assert r.status_code == 200 and r.json()["invoice"]["status"] == "REJECTED"   # final: leaves the queue
    kinds = [a["action"] for a in r.json()["actions"]]
    assert {"SEND_EMAIL", "ROUTE", "REJECT"} <= set(kinds)
    with httpx.Client(base_url=URL, timeout=30) as c:
        done = c.get("/api/v1/invoice-cases", params={"view": "processed"}).json()["cases"]
    assert any(x["invoice_id"] == second and x["can_reopen"] for x in done)
    r = post(second, "reopen", {})                                                   # back for a fresh match
    assert r.status_code == 200 and r.json()["invoice"]["status"] == "AWAITING_APPROVAL"
    assert "REOPEN" in [a["action"] for a in r.json()["actions"]]


def test_invoice_before_goods_receipt_waits_then_matches():
    po = f"PO-LIVE-{RUN}-C"
    send([po_doc(po)])
    inv = new_invoice(po)
    d = case(inv)
    assert d["invoice"]["match_status"] == "AWAITING_RECEIPT"
    assert d["invoice"]["status"] == "ON_HOLD" and d["invoice"]["processing_status"] == "WAITING"
    assert d["decision"] is None

    send([gr_doc(f"GRN-LIVE-{RUN}-C", po, 100)])               # the goods arrive
    d = case(inv, settled=("DONE",))
    assert d["invoice"]["match_status"] == "CLEAN" and d["decision"]["label"] == "THREE_WAY_MATCH"


def test_approval_is_refused_if_the_facts_changed():
    po = f"PO-LIVE-{RUN}-D"
    send([po_doc(po), gr_doc(f"GRN-LIVE-{RUN}-D", po, 100)])
    inv = new_invoice(po)
    d = case(inv)
    dec = d["decision"]
    assert dec["label"] == "THREE_WAY_MATCH"

    send([gr_doc(f"GRN-LIVE-{RUN}-D", po, 60)])                # the warehouse corrects the receipt
    r = post(inv, "approve", {"decision_id": dec["decision_id"], "payload_hash": dec["payload_hash"]})
    assert r.status_code == 409 and "changed" in r.json()["detail"]
    if not agent_on():
        d = case(inv, settled=("DONE",))
        assert d["invoice"]["match_status"] == "EXCEPTIONS"
        assert d["decision"]["decision_id"] != dec["decision_id"]


def test_activity_timeline_shows_the_invoice_steps():
    po = f"PO-LIVE-{RUN}-E"
    send([po_doc(po), gr_doc(f"GRN-LIVE-{RUN}-E", po, 100)])
    inv = new_invoice(po)
    d = case(inv)
    post(inv, "approve", {"decision_id": d["decision"]["decision_id"], "payload_hash": d["decision"]["payload_hash"]})
    with httpx.Client(base_url=URL, timeout=30) as c:
        rec = c.get(f"/api/v1/records/{d['record_id']}").json()
    actions = [a["action"] for a in rec["audit_trail"]]
    assert {"INVOICE_MATCHED", "PROPOSAL_READY", "PROPOSAL_APPROVED"} <= set(actions), actions


# ---- invoices without a usable PO number: code ranks candidates, a person (or the PO's arrival) links one


def test_po_number_typo_finds_the_po_and_a_person_links_it():
    if agent_on():
        pytest.skip("the agent is on: this would spend API credit")
    po = f"PO-LIVE-{RUN}-T"
    send([po_doc(po), gr_doc(f"GRN-LIVE-{RUN}-T", po, 100)])
    typo = f"PO-LIVE-{RUN}-T1"
    inv = new_invoice(typo, link=False)
    d = case(inv)
    assert "PO_FOUND" in {e["check_code"] for e in d["exceptions"]}
    cands = d["match"]["po_candidates"]
    assert cands["candidates"][0]["po_number"] == po, cands
    assert any("close to" in r for r in cands["candidates"][0]["reasons"])
    st = {s["key"]: s for s in d["pipeline"]["stages"]}
    assert st["find_po"]["status"] == "warning"

    assert post(inv, "link-po", {"po_number": "PO-DOES-NOT-EXIST"}).status_code == 409
    r = post(inv, "link-po", {"po_number": po})
    assert r.status_code == 200, r.text
    d = case(inv, settled=("DONE",))
    assert d["invoice"]["match_status"] == "CLEAN", d["match"]["checks"]
    warn = {c["code"] for c in d["match"]["checks"] if not c["passed"]}
    assert "PO_NUMBER_AS_PRINTED" in warn                         # the approver still sees the typo
    st = {s["key"]: s for s in d["pipeline"]["stages"]}
    assert st["find_po"]["status"] == "passed" and st["find_po"]["actor"] == "PERSON"
    assert "LINK_PO" in {a["action"] for a in d["actions"]}


def test_description_only_invoice_is_paired_by_description():
    if agent_on():
        pytest.skip("the agent is on: this would spend API credit")
    po = f"PO-LIVE-{RUN}-G"
    send([po_doc(po), gr_doc(f"GRN-LIVE-{RUN}-G", po, 100)])
    inv = new_invoice(None, link=False, sku=None, description="washer, live test")
    d = case(inv)
    cands = d["match"]["po_candidates"]["candidates"]        # every live PO is for the same item: several fit
    assert cands and all(c["lines"][0]["how"] == "description" for c in cands), cands
    r = post(inv, "link-po", {"po_number": po})
    assert r.status_code == 200, r.text
    d = case(inv, settled=("DONE",))
    line = d["match"]["lines"][0]
    assert line["po_line_number"] == 1                            # the mapping the person saw was kept


def test_invoice_naming_a_po_not_yet_sent_is_linked_when_it_arrives():
    if agent_on():
        pytest.skip("the agent is on: this would spend API credit")
    po = f"PO-LIVE-{RUN}-F"
    inv = new_invoice(po, link=False)
    d = case(inv)
    assert "PO_FOUND" in {e["check_code"] for e in d["exceptions"]}
    send([po_doc(po), gr_doc(f"GRN-LIVE-{RUN}-F", po, 100)])
    d = case(inv, settled=("DONE",), timeout=40)
    start = time.monotonic()
    while d["invoice"]["match_status"] != "CLEAN" and time.monotonic() - start < 30:
        time.sleep(0.5)
        d = case(inv, settled=("DONE",))
    assert d["invoice"]["po_number"] == po and d["invoice"]["match_status"] == "CLEAN", d["match"]["checks"]
    st = {s["key"]: s for s in d["pipeline"]["stages"]}
    assert st["find_po"]["status"] == "passed" and "automatically" in st["find_po"]["summary"]
