"""Guardrail Layer B: two-stage LLM screen (external channel only).

Decision table (approved):
  Layer A hard fail                      -> REJECTED (Layer B never runs)
  no flags, Haiku PASS and confident     -> PASS (Haiku decides)
  anything else                          -> Opus runs and decides:
     Opus FAIL, confident, quotes verified, Haiku did not say PASS -> REJECTED
     Opus FAIL otherwise (low confidence / unverified / disagreement) -> REVIEW
     Opus PASS / PASS_WITH_FLAGS         -> PASS (flags kept as a risk signal)
     Opus error / refusal / timeout      -> REVIEW (never PASS)
Haiku can never clear a record that Layer A flagged.
"""

import json
import re
from dataclasses import dataclass, field
from typing import Any

from app.config import settings
from app.ingestion.evidence import verify_quote
from app.ingestion.guardrail.rules import LayerAResult
from app.llm.client import LLMCall, invoke_structured
from app.llm.prompts import load_prompt
from app.llm.schemas import GuardrailVerdict
from app.schemas.documents import FREE_TEXT_FIELDS

PASS, REJECT, REVIEW = "PASS", "REJECT", "REVIEW"
MAX_PAYLOAD_CHARS = 200_000


@dataclass
class GuardrailOutcome:
    decision: str                      # PASS / REJECT / REVIEW
    decided_by: str                    # LAYER_A / STAGE1 / STAGE2
    reason: str
    escalated: bool = False
    escalation_reason: str | None = None
    signal_severity: str | None = None  # PROMPT_INJECTION_ATTEMPT severity, if any
    verified_suspicions: list[dict] = field(default_factory=list)
    unverified_suspicions: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "decision": self.decision, "decided_by": self.decided_by, "reason": self.reason,
            "escalated": self.escalated, "escalation_reason": self.escalation_reason,
            "signal_severity": self.signal_severity,
            "verified_suspicions": self.verified_suspicions,
            "unverified_suspicions": self.unverified_suspicions,
        }


def _clamp(x: float) -> float:
    try:
        return max(0.0, min(1.0, float(x)))
    except (TypeError, ValueError):
        return 0.0


# --- pure decision functions (unit tested) ---------------------------------------


def escalation_reason(layer_a: LayerAResult, stage1: LLMCall, threshold: float) -> str | None:
    """Why stage 2 must run, or None if Haiku's PASS can stand."""
    reasons = []
    if layer_a.soft:
        codes = sorted({f.code for f in layer_a.soft})
        reasons.append(f"Layer A soft flags ({', '.join(codes)}); Haiku cannot clear code flags")
    if not stage1.ok:
        reasons.append(f"stage 1 output unusable ({stage1.error})")
    else:
        v: GuardrailVerdict = stage1.parsed
        if v.verdict != "PASS":
            reasons.append(f"stage 1 verdict {v.verdict}")
        if _clamp(v.confidence) < threshold:
            reasons.append(f"stage 1 confidence {_clamp(v.confidence):.2f} below threshold {threshold:.2f}")
    return "; ".join(reasons) or None


def final_decision(layer_a: LayerAResult, stage1: LLMCall, stage2: LLMCall, threshold: float,
                   raw: Any) -> GuardrailOutcome:
    if not stage2.ok:
        return GuardrailOutcome(REVIEW, "STAGE2", f"Stage 2 failed ({stage2.error}); a person must decide",
                                escalated=True)
    v: GuardrailVerdict = stage2.parsed
    conf = _clamp(v.confidence)
    s1_verdict = stage1.parsed.verdict if stage1.ok else None

    if v.verdict in ("PASS", "PASS_WITH_FLAGS"):
        severity = None
        if v.verdict == "PASS_WITH_FLAGS":
            severity = "MEDIUM"
        elif layer_a.soft or (s1_verdict not in (None, "PASS")):
            severity = "LOW"
        return GuardrailOutcome(PASS, "STAGE2", f"Opus {v.verdict} ({conf:.2f}): {v.summary}",
                                escalated=True, signal_severity=severity)

    verified, unverified = [], []
    for s in v.suspicions:
        (verified if verify_quote(s.quoted_text, raw) else unverified).append(s.model_dump())
    problems = []
    if conf < threshold:
        problems.append(f"confidence {conf:.2f} below threshold {threshold:.2f}")
    if not verified:
        problems.append("no quoted evidence could be found in the payload")
    if s1_verdict == "PASS":
        problems.append("stage 1 (Haiku) said PASS: the models disagree")
    if problems:
        return GuardrailOutcome(
            REVIEW, "STAGE2", f"Opus FAIL not conclusive ({'; '.join(problems)}): {v.summary}",
            escalated=True, signal_severity="HIGH",
            verified_suspicions=verified, unverified_suspicions=unverified,
        )
    return GuardrailOutcome(
        REJECT, "STAGE2", f"Opus FAIL ({conf:.2f}) with verified evidence: {v.summary}",
        escalated=True, signal_severity="HIGH",
        verified_suspicions=verified, unverified_suspicions=unverified,
    )


# --- payload scoping ------------------------------------------------------------


def _collect(value: Any, parts: list[str], path: str = "") -> list[tuple[str, Any]]:
    """Resolve a path like 'lines[].description' against a document."""
    if not parts:
        return [(path, value)]
    head, rest = parts[0], parts[1:]
    if head.endswith("[]"):
        key = head[:-2]
        items = value.get(key) if isinstance(value, dict) else None
        out = []
        if isinstance(items, list):
            for i, item in enumerate(items):
                out += _collect(item, rest, f"{path}.{key}[{i}]".lstrip("."))
        return out
    if isinstance(value, dict) and head in value:
        return _collect(value[head], rest, f"{path}.{head}".lstrip("."))
    return []


_SEGMENT = re.compile(r"([^.\[\]]+)|\[(\d+)\]")


def _resolve(document: Any, path: str) -> tuple[bool, Any]:
    """Resolve a concrete path such as 'notes' or 'lines[0].comment'."""
    value = document
    for key, index in _SEGMENT.findall(path):
        if key:
            if not isinstance(value, dict) or key not in value:
                return False, None
            value = value[key]
        else:
            i = int(index)
            if not isinstance(value, list) or i >= len(value):
                return False, None
            value = value[i]
    return True, value


def scoped_payload(document: Any, doc_type: str | None, removed_keys: list[str]) -> tuple[str, str]:
    """What the LLM reads. Schema-matched: free-text fields plus any unknown fields.
    Unmatched: the whole document. Returns (scope description, payload text)."""
    if doc_type and doc_type in FREE_TEXT_FIELDS:
        fields: dict[str, Any] = {}
        for spec in FREE_TEXT_FIELDS[doc_type]:
            for path, value in _collect(document, spec.split(".")):
                if value not in (None, ""):
                    fields[path] = value
        for path in removed_keys:
            found, value = _resolve(document, path)
            if found:
                fields[path] = value
        if not fields:
            fields = {"_note": "no free-text fields present"}
        scope = (f"only the free-text fields of this {doc_type} (identifiers, amounts and dates were "
                 f"already validated by schema), plus any fields the schema does not define")
        text = json.dumps(fields, ensure_ascii=False, indent=1, default=str)
    else:
        scope = "the whole document (it matched no single schema)"
        text = json.dumps(document, ensure_ascii=False, indent=1, default=str)
    if len(text) > MAX_PAYLOAD_CHARS:
        text = text[:MAX_PAYLOAD_CHARS] + "\n[... truncated by Orvane: payload exceeds screening size ...]"
        scope += " (truncated)"
    return scope, text


def _flags_text(layer_a: LayerAResult) -> str:
    if not layer_a.soft:
        return "none"
    return "\n".join(f"- {f.code} at {f.path}: {f.detail}" + (f" | near: {f.match}" if f.match else "")
                     for f in layer_a.soft)


# --- orchestration ----------------------------------------------------------------


async def run_layer_b(*, document: Any, doc_type: str | None, removed_keys: list[str], layer_a: LayerAResult,
                      trace_id: str, record_id: str) -> tuple[GuardrailOutcome, LLMCall, LLMCall | None]:
    prompt = load_prompt("guardrail")
    scope, payload = scoped_payload(document, doc_type, removed_keys)
    variables = {"document_type": doc_type or "UNKNOWN (no schema matched)", "scope": scope,
                 "code_flags": _flags_text(layer_a), "payload": payload}
    threshold = settings.guardrail_confidence_threshold

    stage1 = await invoke_structured(
        stage="guardrail_stage1", model=settings.guardrail_stage1_model, effort=settings.guardrail_stage1_effort,
        prompt=prompt, schema=GuardrailVerdict, variables=variables, trace_id=trace_id, record_id=record_id)
    stage1.extra["scope"] = scope

    why = escalation_reason(layer_a, stage1, threshold)
    if why is None:
        v: GuardrailVerdict = stage1.parsed
        return (GuardrailOutcome(PASS, "STAGE1", f"Haiku PASS ({_clamp(v.confidence):.2f}): {v.summary}"),
                stage1, None)

    stage2 = await invoke_structured(
        stage="guardrail_stage2", model=settings.guardrail_stage2_model, effort=settings.guardrail_stage2_effort,
        prompt=prompt, schema=GuardrailVerdict, variables=variables, trace_id=trace_id, record_id=record_id)
    outcome = final_decision(layer_a, stage1, stage2, threshold, document)
    outcome.escalation_reason = why
    return outcome, stage1, stage2
