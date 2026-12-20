"""The pipeline map is built from hand-written audit trails: no database."""

from app.repositories.pipeline_trace import build

T = iter(f"2026-12-20T10:{i // 60:02d}:{i % 60:02d}+00:00" for i in range(3600))


def ev(_action, actor="SYSTEM", **details):
    return {"audit_id": _action, "action": _action, "actor_type": actor, "actor_id": "system", "details": details,
            "created_at": next(T)}


def rec(status, channel="EXTERNAL", **kw):
    return {"processing_status": status, "source_channel": channel, "record_type": kw.pop("record_type", "INVOICE"),
            "guardrail_status": kw.pop("guardrail_status", "PASSED"), "attempt_count": 1, **kw}


def stages(p):
    return {s["key"]: s for s in p["stages"]}


def test_erp_missing_parent_stops_at_save():
    trail = [ev("INTAKE_RECEIVED", channel="INTERNAL"), ev("PROCESSING_STARTED"), ev("GUARDRAIL_LAYER_A", hard=[], soft=[]),
             ev("SCHEMA_VALIDATION", valid=True, document_type="PO"),
             ev("GUARDRAIL_DECISION", decision="PASS", decided_by="LAYER_A"),
             ev("DEPENDENCY_MISSING", missing="supplier X")]
    p = build(rec("FAILED", "INTERNAL", record_type="PO"), trail)
    st = stages(p)
    assert [s["key"] for s in p["stages"]] == ["received", "code_checks", "schema", "save"]
    assert st["save"]["status"] == "exit" and "supplier X" in st["save"]["summary"]
    assert p["stopped_at"] == "save" and p["outcome"] == "Failed" and p["ai_steps"] == 0


def test_injection_rejected_by_code_never_reaches_ai():
    trail = [ev("INTAKE_RECEIVED"), ev("PROCESSING_STARTED"),
             ev("GUARDRAIL_LAYER_A", hard=[{"code": "SCRIPT_TAG"}], soft=[]),
             ev("GUARDRAIL_DECISION", decision="REJECT", decided_by="LAYER_A", reason="Hard code checks failed: SCRIPT_TAG"),
             ev("RISK_SIGNAL_RAISED", signal_code="PROMPT_INJECTION_ATTEMPT", severity="HIGH", detector="guardrail_layer_a")]
    p = build(rec("REJECTED", guardrail_status="FAILED", record_type="UNKNOWN"), trail)
    st = stages(p)
    assert st["code_checks"]["status"] == "exit"
    assert st["code_checks"]["signals"][0]["code"] == "PROMPT_INJECTION_ATTEMPT"
    assert st["ai_screen"]["status"] == "not_reached" and st["ai_screen"]["actor"] == "AI"
    assert p["outcome"] == "Rejected"


def test_failed_model_calls_hold_for_a_person():
    trail = [ev("INTAKE_RECEIVED"), ev("PROCESSING_STARTED"), ev("GUARDRAIL_LAYER_A", hard=[], soft=[]),
             ev("SCHEMA_MATCH", chosen_type="INVOICE"),
             ev("GUARDRAIL_STAGE1", "AI_AGENT", error="400 Your credit balance is too low", model="claude-haiku-5-5", cost_usd="0"),
             ev("GUARDRAIL_STAGE2", "AI_AGENT", error="400 Your credit balance is too low", model="claude-opus-5-5", cost_usd="0"),
             ev("GUARDRAIL_DECISION", decision="UNCERTAIN", decided_by="STAGE2", reason="Stage 2 failed")]
    p = build(rec("REVIEW_REQUIRED", guardrail_status="PENDING", review_reason="GUARDRAIL_UNCERTAIN"), trail)
    st = stages(p)
    assert st["ai_screen"]["status"] == "failed" and "credit balance" in st["ai_screen"]["summary"]
    assert st["guardrail"]["status"] == "held"
    assert st["classify"]["status"] == "not_reached"
    assert st["decision"]["status"] == "held" and st["decision"]["actor"] == "PERSON"
    assert p["outcome"] == "Waiting for a person"


def test_clean_match_skips_the_agent_and_waits_for_approval():
    trail = [ev("INTAKE_RECEIVED"), ev("PROCESSING_STARTED"), ev("GUARDRAIL_LAYER_A", hard=[], soft=[]),
             ev("SCHEMA_MATCH", chosen_type="INVOICE"),
             ev("GUARDRAIL_STAGE1", "AI_AGENT", output={"verdict": "PASS", "confidence": 0.97}, model="claude-haiku-5-5", cost_usd="0.0004"),
             ev("GUARDRAIL_DECISION", decision="PASS", decided_by="STAGE1", escalated=False, reason="clean"),
             ev("CLASSIFIED", document_type="INVOICE", method="SCHEMA"), ev("EXTRACTION_VERIFIED", problems=[]),
             ev("PERSISTED", remarks="Invoice stored"),
             ev("INVOICE_MATCHED", outcome="CLEAN", failed_checks=[]),
             ev("PROPOSAL_READY", action="APPROVE_FULL", amount="1180.00", decided_by="CODE", review_label="THREE_WAY_MATCH")]
    inv = {"status": "AWAITING_APPROVAL", "match_status": "CLEAN", "processing_status": "DONE"}
    p = build(rec("PROCESSED"), trail, inv)
    st = stages(p)
    assert st["ai_second"]["status"] == "skipped"
    assert st["extract"]["status"] == "skipped"
    assert st["match"]["status"] == "passed"
    assert st["agent"]["status"] == "skipped" and "clean" in st["agent"]["summary"].lower()
    assert st["decision"]["status"] == "held"
    assert p["ai_steps"] == 1 and p["ai_cost_usd"] == 0.0004


def test_exceptions_with_agent_off_and_approval():
    trail = [ev("INTAKE_RECEIVED"), ev("PROCESSING_STARTED"), ev("GUARDRAIL_LAYER_A", hard=[], soft=[]),
             ev("CLASSIFIED", document_type="INVOICE", method="SCHEMA"), ev("PERSISTED", remarks="stored"),
             ev("INVOICE_MATCHED", outcome="EXCEPTIONS", failed_checks=["PRICE_TOLERANCE"]),
             ev("PROPOSAL_READY", action="NEEDS_HUMAN", decided_by="CODE", review_label="NEEDS_PERSON"),
             {**ev("PROPOSAL_APPROVED", "HUMAN", action="APPROVE_PARTIAL", amount="900.00", note="ok"), "actor_id": "Asha Rao"}]
    inv = {"status": "APPROVED", "match_status": "EXCEPTIONS", "processing_status": "DONE"}
    p = build(rec("PROCESSED"), trail, inv, agent_enabled=False)
    st = stages(p)
    assert st["match"]["status"] == "warning" and st["match"]["failed_checks"] == ["PRICE_TOLERANCE"]
    assert "turned off" in st["agent"]["summary"].lower()
    assert st["decision"]["status"] == "passed" and "Asha Rao" in st["decision"]["summary"]
    assert p["outcome"] == "Approved"


def test_person_release_overrides_held_guardrail():
    trail = [ev("INTAKE_RECEIVED"), ev("PROCESSING_STARTED"), ev("GUARDRAIL_LAYER_A", hard=[], soft=[]),
             ev("GUARDRAIL_DECISION", decision="UNCERTAIN", decided_by="STAGE2", reason="unsure"),
             {**ev("GUARDRAIL_REVIEW_RELEASE", "HUMAN", note="checked"), "actor_id": "Asha Rao"},
             ev("PROCESSING_STARTED"), ev("CLASSIFIED", document_type="EMAIL", method="SCHEMA"),
             ev("EXTRACTION_VERIFIED", problems=[]),
             ev("RISK_SIGNAL_RAISED", signal_code="UNVERIFIED_SENDER", severity="MEDIUM", detector="email_unverified_sender"),
             ev("PERSISTED", remarks="Email stored")]
    p = build(rec("PROCESSED", record_type="EMAIL"), trail)
    st = stages(p)
    assert st["guardrail"]["status"] == "passed" and st["guardrail"]["actor"] == "PERSON"
    assert st["guardrail"].get("note") == "Result kept from an earlier attempt"
    assert st["save"]["signals"][0]["code"] == "UNVERIFIED_SENDER"
    assert p["outcome"] == "Completed"


# ---- checkpoints: the simplified map

def cps(p):
    return {c["key"]: c for c in p["checkpoints"]}


def test_checkpoints_rejected_by_code_take_the_exit_without_ai():
    trail = [ev("INTAKE_RECEIVED"), ev("PROCESSING_STARTED"),
             ev("GUARDRAIL_LAYER_A", hard=[{"code": "SCRIPT_TAG"}], soft=[]),
             ev("GUARDRAIL_DECISION", decision="REJECT", decided_by="LAYER_A", reason="Hard code checks failed"),
             ev("RISK_SIGNAL_RAISED", signal_code="PROMPT_INJECTION_ATTEMPT", severity="HIGH", detector="guardrail_layer_a")]
    p = build(rec("REJECTED", guardrail_status="FAILED", record_type="UNKNOWN"), trail)
    c = cps(p)
    assert [k for k in c] == ["received", "guardrail", "read", "save"]      # no Decide box for a non-invoice
    g = c["guardrail"]
    assert g["status"] == "exit" and g["actor"] == "CODE" and g["who"] == "code"   # code rejected it: no model called
    assert {b["label"]: b["taken"] for b in g["branches"]} == {"Rejected": True, "Held for a person": False}
    assert g["signals"][0]["code"] == "PROMPT_INJECTION_ATTEMPT"
    assert c["read"]["status"] == "not_reached" and p["stopped_cp"] == "guardrail"


def test_checkpoints_failed_calls_are_held_and_marked():
    trail = [ev("INTAKE_RECEIVED"), ev("PROCESSING_STARTED"), ev("GUARDRAIL_LAYER_A", hard=[], soft=[]),
             ev("SCHEMA_MATCH", chosen_type="INVOICE"),
             ev("GUARDRAIL_STAGE1", "AI_AGENT", error="400 credit balance is too low", model="claude-haiku-5-5"),
             ev("GUARDRAIL_STAGE2", "AI_AGENT", error="400 credit balance is too low", model="claude-opus-5-5"),
             ev("GUARDRAIL_DECISION", decision="UNCERTAIN", decided_by="STAGE2", reason="Stage 2 failed")]
    p = build(rec("REVIEW_REQUIRED", guardrail_status="PENDING", review_reason="GUARDRAIL_UNCERTAIN"), trail)
    g = cps(p)["guardrail"]
    assert g["status"] == "held" and g["ai_failed"] and g["who"] == "Haiku · Opus"
    assert g["steps"] == ["code_checks", "schema_match", "ai_screen", "ai_second", "guardrail"]
    assert [b["label"] for b in g["branches"] if b["taken"]] == ["Held for a person"]


def test_checkpoints_clean_match_takes_the_shortcut():
    trail = [ev("INTAKE_RECEIVED"), ev("PROCESSING_STARTED"), ev("GUARDRAIL_LAYER_A", hard=[], soft=[]),
             ev("SCHEMA_MATCH", chosen_type="INVOICE"),
             ev("GUARDRAIL_STAGE1", "AI_AGENT", output={"verdict": "PASS", "confidence": 0.97}, model="claude-haiku-5-5", cost_usd="0.0004"),
             ev("GUARDRAIL_DECISION", decision="PASS", decided_by="STAGE1", escalated=False, reason="clean"),
             ev("CLASSIFIED", document_type="INVOICE", method="SCHEMA"), ev("EXTRACTION_VERIFIED", problems=[]),
             ev("PERSISTED", remarks="Invoice stored"),
             ev("INVOICE_MATCHED", outcome="CLEAN", failed_checks=[]),
             ev("PROPOSAL_READY", action="APPROVE_FULL", amount="1180.00", decided_by="CODE", review_label="THREE_WAY_MATCH")]
    p = build(rec("PROCESSED"), trail, {"status": "AWAITING_APPROVAL", "match_status": "CLEAN", "processing_status": "DONE"})
    c = cps(p)
    assert c["guardrail"]["status"] == "passed" and c["guardrail"]["who"] == "Haiku" and c["guardrail"]["cost_usd"] == 0.0004
    assert c["read"]["actor"] == "CODE"
    assert c["match"]["branches"] == [{"kind": "shortcut", "label": "Clean: no agent needed", "taken": True}]
    assert c["agent"]["status"] == "skipped" and c["agent"]["actor"] == "AI"
    assert c["decide"]["status"] == "held" and c["decide"]["actor"] == "PERSON"
    assert p["stopped_cp"] == "decide"


def test_checkpoints_erp_has_no_held_route():
    trail = [ev("INTAKE_RECEIVED", channel="INTERNAL"), ev("PROCESSING_STARTED"), ev("GUARDRAIL_LAYER_A", hard=[], soft=[]),
             ev("SCHEMA_VALIDATION", valid=True, document_type="PO"),
             ev("GUARDRAIL_DECISION", decision="PASS", decided_by="LAYER_A"), ev("DEPENDENCY_MISSING", missing="supplier X")]
    c = cps(build(rec("FAILED", "INTERNAL", record_type="PO"), trail))
    assert list(c) == ["received", "guardrail", "save"]
    assert [b["label"] for b in c["guardrail"]["branches"]] == ["Rejected"] and c["guardrail"]["who"] == "code"
    assert c["save"]["status"] == "exit" and c["save"]["branches"] == [{"kind": "exit", "label": "Failed", "taken": True}]
