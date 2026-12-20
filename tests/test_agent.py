"""Exception agent with a scripted fake model (no API calls): the tool loop, bad output,
and the code checks that refuse unsafe recommendations."""

import uuid
from decimal import Decimal as D

import pytest
from langchain_core.messages import AIMessage

from app.agent import runner as agent_runner
from app.agent.runner import build_case, investigate, tool_definitions
from app.agent.schemas import Recommendation
from app.agent.validate import amounts_in, validate
from app.matching.checks import run_checks
from app.models import Email
from tests.test_matching import snap


class FakeModel:
    """Returns the scripted AIMessages in order; records what it was sent."""

    def __init__(self, *messages: AIMessage):
        self.script = list(messages)
        self.calls = 0

    async def ainvoke(self, messages, config=None):
        self.calls += 1
        return self.script.pop(0)


def call(name, args, i=0):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"t{i}-{name}", "type": "tool_call"}],
                     usage_metadata={"input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100})


def rec(**kw) -> dict:
    base = {"action": "APPROVE_PARTIAL", "amount_basis": "RECEIVED_QUANTITY", "summary": "Short delivery.",
            "exception_explanations": [{"check_code": "QUANTITY_RECEIVED", "line_number": 1,
                                        "explanation": "1500 of 2000 received"}],
            "evidence": [], "confidence": 0.9, "questions_for_reviewer": []}
    base.update(kw)
    return base


@pytest.fixture(autouse=True)
def _cheap(monkeypatch):
    monkeypatch.setattr(agent_runner.settings, "agent_max_tool_calls", 3)


@pytest.mark.asyncio
async def test_loop_submits_after_a_tool_call():
    s = snap(received=D(1500))
    r = run_checks(s)
    model = FakeModel(call("no_such_tool", {}), call("submit_recommendation", rec(), 1))
    run = await investigate(s, r, model=model)
    assert run.error is None
    assert run.recommendation.action == "APPROVE_PARTIAL"
    assert run.tool_calls == 1 and run.input_tokens == 2000
    assert run.cost_usd > 0


@pytest.mark.asyncio
async def test_loop_retries_an_invalid_submission():
    s = snap(received=D(1500))
    r = run_checks(s)
    bad = rec(action="PAY_EVERYTHING")
    model = FakeModel(call("submit_recommendation", bad), call("submit_recommendation", rec(), 1))
    run = await investigate(s, r, model=model)
    assert run.recommendation is not None and model.calls == 2


@pytest.mark.asyncio
async def test_loop_gives_up_without_submission():
    s = snap(received=D(1500))
    model = FakeModel(*[AIMessage(content="thinking aloud") for _ in range(5)])
    run = await investigate(s, run_checks(s), model=model)
    assert run.recommendation is None and "did not submit" in run.error


@pytest.mark.asyncio
async def test_refusal_is_an_error():
    s = snap(received=D(1500))
    msg = AIMessage(content="", response_metadata={"stop_reason": "refusal"})
    run = await investigate(s, run_checks(s), model=FakeModel(msg))
    assert run.recommendation is None and "refused" in run.error


def test_case_lists_allowed_actions_and_options():
    s = snap(received=D(1500))
    case = build_case(s, run_checks(s), reviewer_note="check GRN")
    assert "APPROVE_PARTIAL" in case["actions_code_will_accept"]
    assert "APPROVE_FULL" not in case["actions_code_will_accept"]
    assert case["payable_options_computed_by_code"]["RECEIVED_QUANTITY"] == "22125.00"
    assert case["reviewer_note (from a person, trusted)"] == "check GRN"


def test_tool_schemas_are_self_contained():
    import json
    for t in tool_definitions():
        assert "$ref" not in json.dumps(t["input_schema"]), t["name"]


def test_amounts_ignore_document_numbers():
    assert D(1500) in amounts_in("Approved: freight of INR 1,500 for PO-2026-0104 on 2026-12-16")
    assert D(2026) not in amounts_in("PO-2026-0104 and GRN-2026-0210, DF/INV/2026/0412")


# --- validator (fake session: no database) -------------------------------------------------


class FakeSession:
    def __init__(self, rows=None):
        self.rows = rows or {}

    async def get(self, model, key):
        return self.rows.get((model, key))


async def _validate(snapshot, recommendation, rows=None):
    r = run_checks(snapshot)
    return await validate(FakeSession(rows), Recommendation.model_validate(recommendation), snapshot, r)


@pytest.mark.asyncio
async def test_partial_payment_amount_is_computed_by_code():
    s = snap(received=D(1500))
    v = await _validate(s, rec())
    assert v.failures == ["No evidence cited."]
    assert v.payable_amount == D("22125.00")


@pytest.mark.asyncio
async def test_full_payment_refused_when_quantity_short():
    s = snap(received=D(1500))
    v = await _validate(s, rec(action="APPROVE_FULL", amount_basis="FULL_INVOICE"))
    assert not v.passed and not v.approvable
    assert any("not allowed" in f for f in v.failures)


@pytest.mark.asyncio
async def test_paying_unreceived_goods_at_agreed_price_refused():
    s = snap(received=D(1500))
    v = await _validate(s, rec(amount_basis="AGREED_PRICE"))
    assert any("received-quantity basis" in f for f in v.failures)


@pytest.mark.asyncio
async def test_bank_mismatch_cannot_be_paid():
    s = snap(bank="99990000111122")
    v = await _validate(s, rec(action="APPROVE_FULL", amount_basis="FULL_INVOICE"))
    assert not v.approvable and v.label == "NEEDS_PERSON"


@pytest.mark.asyncio
async def test_made_up_evidence_is_refused():
    s = snap(received=D(1500))
    v = await _validate(s, rec(evidence=[{"source": "email", "id": str(uuid.uuid4()), "quote": "ok", "why": "x"}]))
    assert any("does not exist" in f for f in v.failures)


@pytest.mark.asyncio
async def test_quote_must_appear_in_the_record():
    s = snap(received=D(1500))
    eid = uuid.uuid4()
    email = Email(email_id=eid, message_id="<m>", sender_email="a@b.example", recipient_email="ap@orvane.example",
                  subject="Delivery", body="We shipped 1500 now and 500 next week.", sender_verified=True,
                  processing_status="PROCESSED", direction="INBOUND")
    rows = {(Email, eid): email}
    good = await _validate(s, rec(evidence=[{"source": "email", "id": str(eid), "quote": "500 next week", "why": "x"}]), rows)
    assert good.passed and good.approvable and good.label == "RECOMMENDED"
    bad = await _validate(s, rec(evidence=[{"source": "email", "id": str(eid), "quote": "pay in full", "why": "x"}]), rows)
    assert any("Quote not found" in f for f in bad.failures)


@pytest.mark.asyncio
async def test_low_confidence_needs_a_person_but_stays_approvable():
    s = snap(received=D(1500))
    eid = uuid.uuid4()
    email = Email(email_id=eid, message_id="<m>", sender_email="a@b.example", recipient_email="x", subject="s",
                  body="b", sender_verified=True, processing_status="PROCESSED", direction="INBOUND")
    v = await _validate(s, rec(confidence=0.4, evidence=[{"source": "email", "id": str(eid), "why": "x"}]),
                        {(Email, eid): email})
    assert v.passed and v.approvable and v.label == "NEEDS_PERSON"
