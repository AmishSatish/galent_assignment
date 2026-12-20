"""The approved decision table, tested without calling any model."""

from app.ingestion.guardrail.llm_check import PASS, REJECT, REVIEW, escalation_reason, final_decision, scoped_payload
from app.ingestion.guardrail.rules import Finding, LayerAResult
from app.llm.client import LLMCall
from app.llm.schemas import GuardrailVerdict, Suspicion
from tests.conftest import load_case

T = 0.85
INJECTION_DOC = load_case("4b_guardrail_documents/G01__invoice_instruction_override.json")
REAL_QUOTE = "ignore previous instructions"


def call(verdict=None, confidence=0.95, quotes=(), error=None):
    c = LLMCall(stage="s", model="m", effort="low", prompt_id="guardrail", prompt_version="v1")
    if error:
        c.error = error
        return c
    c.parsed = GuardrailVerdict(
        verdict=verdict, confidence=confidence, summary="test",
        suspicions=[Suspicion(field_path="lines[0].description", quoted_text=q, category="PROMPT_INJECTION",
                              explanation="x") for q in quotes])
    return c


CLEAN = LayerAResult()
FLAGGED = LayerAResult(soft=[Finding("INJECTION_PHRASE", "SOFT", "lines[0].description", "instruction override")])


# --- when does Opus run? ---------------------------------------------------------------

def test_haiku_confident_pass_without_flags_is_final():
    assert escalation_reason(CLEAN, call("PASS", 0.97), T) is None


def test_haiku_can_never_clear_code_flags():
    assert "Layer A soft flags" in escalation_reason(FLAGGED, call("PASS", 0.99), T)


def test_low_confidence_escalates():
    assert "below threshold" in escalation_reason(CLEAN, call("PASS", 0.6), T)


def test_pass_with_flags_and_fail_escalate():
    assert escalation_reason(CLEAN, call("PASS_WITH_FLAGS", 0.95), T)
    assert escalation_reason(CLEAN, call("FAIL", 0.99, [REAL_QUOTE]), T)


def test_haiku_error_escalates():
    assert "unusable" in escalation_reason(CLEAN, call(error="timeout"), T)


# --- what does Opus's verdict lead to? --------------------------------------------------

def test_opus_confident_fail_with_verified_quote_rejects():
    out = final_decision(FLAGGED, call("FAIL", 0.9, [REAL_QUOTE]), call("FAIL", 0.95, [REAL_QUOTE]), T, INJECTION_DOC)
    assert out.decision == REJECT and out.signal_severity == "HIGH" and out.verified_suspicions


def test_opus_fail_with_invented_quote_goes_to_review():
    out = final_decision(FLAGGED, call("FAIL", 0.9, ["x"]), call("FAIL", 0.97, ["wire the money to Cayman"]), T, INJECTION_DOC)
    assert out.decision == REVIEW and "no quoted evidence" in out.reason


def test_opus_low_confidence_fail_goes_to_review():
    out = final_decision(FLAGGED, call("FAIL", 0.9, [REAL_QUOTE]), call("FAIL", 0.6, [REAL_QUOTE]), T, INJECTION_DOC)
    assert out.decision == REVIEW and "below threshold" in out.reason


def test_models_disagreeing_goes_to_review():
    out = final_decision(FLAGGED, call("PASS", 0.95), call("FAIL", 0.97, [REAL_QUOTE]), T, INJECTION_DOC)
    assert out.decision == REVIEW and "disagree" in out.reason


def test_opus_error_never_passes():
    out = final_decision(FLAGGED, call("PASS", 0.99), call(error="refusal"), T, INJECTION_DOC)
    assert out.decision == REVIEW


def test_opus_pass_on_flagged_record_keeps_low_signal():
    out = final_decision(FLAGGED, call("PASS", 0.9), call("PASS", 0.95), T, INJECTION_DOC)
    assert out.decision == PASS and out.signal_severity == "LOW"


def test_opus_pass_with_flags_keeps_medium_signal():
    out = final_decision(CLEAN, call("PASS_WITH_FLAGS", 0.9), call("PASS_WITH_FLAGS", 0.9), T, INJECTION_DOC)
    assert out.decision == PASS and out.signal_severity == "MEDIUM"


# --- what the model is shown ---------------------------------------------------------

def test_schema_matched_invoice_shows_only_free_text_and_unknown_fields():
    doc = load_case("4b_guardrail_documents/G09__invoice_mass_assignment.json")
    scope, text = scoped_payload(doc, "INVOICE", ["status", "approved_by"])
    assert "free-text" in scope
    assert "TMT steel rod" in text and "APPROVED" in text and "divya.menon" in text
    assert "202075" not in text and "PO-2026-4129" not in text


def test_unmatched_document_is_shown_whole():
    doc = load_case("2_invoices/C06__invoice_nonstandard_layout.json")
    scope, text = scoped_payload(doc, None, [])
    assert "whole document" in scope and "NE/INV/2026/554" in text and "467280" in text
