"""The pipeline map for one record: every stage it can pass through, what happened at each, and
where it stopped.

Built from the audit log (each pipeline step already writes one) plus the record and its invoice.
`build()` is pure so it can be tested on hand-written trails; `for_record()` loads the inputs.

Stage status values:
  passed       the stage ran and the record moved on
  warning      it ran and found something, but the record moved on (e.g. invoice exceptions)
  failed       a step failed (e.g. a model call errored) and the next stage decided what to do
  exit         the pipeline stopped here (rejected, failed, irrelevant)
  held         the pipeline stopped here and is waiting for a person
  waiting      paused, will continue by itself (dependency, goods receipt)
  running      in progress now
  skipped      not needed for this record (reason given)
  not_reached  never reached because the pipeline stopped earlier
  pending      not reached yet (record still moving)

Actor: CODE, AI or PERSON. Only AI stages call a model.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings

CODE, AI, PERSON = "CODE", "AI", "PERSON"

REASON = {
    "GUARDRAIL_UNCERTAIN": "guardrail unsure", "POSSIBLE_DUPLICATE": "possible duplicate",
    "MASTER_DATA_CHANGE": "master data change", "EXTERNAL_MASTER_DATA": "master data from outside",
    "EXTRACTION_INCOMPLETE": "incomplete extraction",
}
ACTION_TEXT = {
    "APPROVE_FULL": "approve in full", "APPROVE_PARTIAL": "short-pay", "HOLD_FOR_RECEIPT": "hold for goods receipt",
    "REQUEST_CREDIT_NOTE": "request a credit note", "REJECT_DUPLICATE": "reject as duplicate",
    "ROUTE_SUPPLIER_MASTER": "route to supplier master", "ROUTE_BUYER": "route to buyer", "NEEDS_HUMAN": "needs a person",
}

# Stage definitions: key -> (label, actor, description of what the stage does)
STAGES: dict[str, tuple[str, str, str]] = {
    "received": ("Received", CODE, "Stored as received; unreadable input is rejected here."),
    "code_checks": ("Guardrail code checks", CODE, "Size, structure and injection patterns (scripts, hidden text)."),
    "schema": ("Strict schema", CODE, "ERP documents must match their template exactly."),
    "schema_match": ("Schema match", CODE, "Which document types the payload fits."),
    "ai_screen": ("Haiku screen", AI, "A fast model reads the document for manipulation or fraud."),
    "ai_second": ("Opus second look", AI, "A stronger model looks again when Haiku is unsure or code flagged something."),
    "guardrail": ("Guardrail decision", CODE, "Code combines the checks: pass, hold for a person, or reject."),
    "classify": ("Classify", CODE, "Decide the document type: by schema, or by a model when no schema fits."),
    "extract": ("Extract fields", AI, "A model maps a free-form document onto Orvane's format."),
    "verify": ("Verify extraction", CODE, "Every extracted amount and ID must appear in the original."),
    "save": ("Checks and save", CODE, "Duplicates, references, master-data rules and risk detectors; then saved."),
    "match": ("Three-way match", CODE, "PO, goods receipts and invoice compared: prices, quantities, tolerance."),
    "find_po": ("Find the PO", CODE, "Only when the invoice has no PO number, or one the ERP does not have: code "
                "ranks the supplier's POs by SKU, description, units, price and quantity. A person links one."),
    "agent": ("Exception agent", AI, "Only on exceptions: reads the evidence and proposes an action."),
    "agent_check": ("Check the agent's proposal", CODE, "Code verifies the agent's evidence, amount and action."),
    "proposal": ("Proposal", CODE, "What goes to the approver, with the amount code computed."),
    "decision": ("Person decides", PERSON, "A person approves, rejects, routes or holds. Nothing pays without this."),
}

EXTERNAL_PATH = ["received", "code_checks", "schema_match", "ai_screen", "ai_second", "guardrail",
                 "classify", "extract", "verify", "save"]
INTERNAL_PATH = ["received", "code_checks", "schema", "save"]
INVOICE_PATH = ["match", "find_po", "agent", "agent_check", "proposal", "decision"]

ACTION_STAGE = {
    "INTAKE_RECEIVED": "received", "INTAKE_REJECTED": "received",
    "GUARDRAIL_LAYER_A": "code_checks", "SCHEMA_VALIDATION": "schema", "SCHEMA_MATCH": "schema_match",
    "GUARDRAIL_STAGE1": "ai_screen", "GUARDRAIL_STAGE2": "ai_second",
    "GUARDRAIL_REVIEW_RELEASE": "guardrail", "GUARDRAIL_REVIEW_REJECT": "guardrail",
    "CLASSIFICATION_LLM": "classify", "CLASSIFIED": "classify",
    "EXTRACTION_LLM": "extract", "EXTRACTION_VERIFIED": "verify",
    "PERSISTED": "save", "HELD_FOR_REVIEW": "save", "PERSIST_FAILED": "save", "DEPENDENCY_WAIT": "save",
    "DEPENDENCY_MISSING": "save", "RISK_SIGNAL_RAISED": "save", "PIPELINE_ERROR": "save",
    "INVOICE_MATCHED": "match", "INVOICE_ON_HOLD": "match", "INVOICE_PROCESSING_FAILED": "match",
    "PO_CANDIDATES_FOUND": "find_po", "INVOICE_PO_LINKED": "find_po",
    "AGENT_INVESTIGATED": "agent", "AGENT_OUTPUT_CHECKED": "agent_check", "PROPOSAL_READY": "proposal",
    "PROPOSAL_APPROVED": "decision", "PROPOSAL_REJECTED": "decision", "APPROVAL_REFUSED_STALE": "decision",
    "EMAIL_SENT": "decision", "REVIEWER_ROUTE": "decision", "REVIEWER_HOLD": "decision",
    "REVIEWER_ASK_AGENT_AGAIN": "decision", "INVOICE_SUPERSEDED": "decision",
    "DUPLICATE_REVIEW_NOT_DUPLICATE": "decision", "DUPLICATE_REVIEW_CONFIRM_DUPLICATE": "decision",
    "REPROCESS_REQUESTED": "decision", "RISK_SIGNAL_ACKNOWLEDGED": "decision", "RISK_SIGNAL_DISMISSED": "decision",
    "RECORD_DISMISSED": "decision", "INVOICE_REOPENED": "decision",
}
# The map shows checkpoints; each groups the stages above (shown when the checkpoint is opened).
CHECKPOINTS: list[tuple[str, str, list[str]]] = [
    ("received", "Received", ["received"]),
    ("guardrail", "Guardrail", ["code_checks", "schema", "schema_match", "ai_screen", "ai_second", "guardrail"]),
    ("read", "Read", ["classify", "extract", "verify"]),
    ("save", "Save", ["save"]),
    ("match", "Match", ["match", "find_po"]),
    ("agent", "Agent", ["agent", "agent_check"]),
    ("decide", "Decide", ["proposal", "decision"]),
]
STEP_LABEL = {
    "received": "Stored", "code_checks": "Code checks", "schema": "ERP template", "schema_match": "Schema fit",
    "ai_screen": "Haiku screen", "ai_second": "Opus second look", "guardrail": "Decision",
    "classify": "Document type", "extract": "Extract fields", "verify": "Check against the original",
    "save": "Duplicates, references, rules", "match": "Three-way match", "find_po": "Find the PO",
    "agent": "Agent proposes", "agent_check": "Code checks the proposal", "proposal": "Proposal", "decision": "Person decides",
}
_UNUSED = ("skipped", "not_reached", "pending")
_RANK = ["exit", "held", "waiting", "running"]

# A person's last action, as a phrase ("... by Asha").
HUMAN_TEXT = {
    "REVIEWER_ASK_AGENT_AGAIN": "asked for a fresh look", "REVIEWER_ROUTE": "routed", "REVIEWER_HOLD": "put on hold",
    "EMAIL_SENT": "email sent", "PROPOSAL_REJECTED": "proposal rejected", "PROPOSAL_APPROVED": "approved",
    "APPROVAL_REFUSED_STALE": "approval refused (facts changed)", "INVOICE_PO_LINKED": "PO linked",
    "RISK_SIGNAL_ACKNOWLEDGED": "signal acknowledged", "RISK_SIGNAL_DISMISSED": "signal dismissed",
    "INVOICE_REOPENED": "reopened",
}
# Events that belong to the invoice's life, not to one pass of the intake pipeline.
INVOICE_LEVEL = {k for k, v in ACTION_STAGE.items() if v in INVOICE_PATH}
# Human actions that resolve a held record (they never belong to "an attempt").
HUMAN_ACTIONS = {"GUARDRAIL_REVIEW_RELEASE", "GUARDRAIL_REVIEW_REJECT", "DUPLICATE_REVIEW_NOT_DUPLICATE",
                 "DUPLICATE_REVIEW_CONFIRM_DUPLICATE", "REPROCESS_REQUESTED", "RISK_SIGNAL_ACKNOWLEDGED",
                 "RISK_SIGNAL_DISMISSED", "RECORD_DISMISSED"}


def _w(s: Any) -> str:
    return str(s or "").replace("_", " ").lower()


def _err(e: str | None) -> str:
    if not e:
        return ""
    low = e.lower()
    if "credit balance" in low:
        return "credit balance too low"
    return e.split("(request_id")[0][:160]


def _ts(a: dict | None) -> str | None:
    return a.get("created_at") if a else None


def _stage(key: str, status: str, summary: str = "", *, actor: str | None = None, events: list[dict] | None = None,
           **extra) -> dict:
    label, default_actor, about = STAGES[key]
    evs = events or []
    out = {"key": key, "label": extra.pop("label", label), "actor": actor or default_actor, "status": status,
           "summary": summary, "about": about, "at": _ts(evs[-1]) if evs else None,
           "started_at": _ts(evs[0]) if evs else None,
           "events": [{"audit_id": e.get("audit_id"), "action": e["action"], "actor_type": e.get("actor_type"),
                       "actor_id": e.get("actor_id"), "at": e.get("created_at"), "details": e.get("details"),
                       "before": e.get("before_value"), "after": e.get("after_value")} for e in evs]}
    out.update({k: v for k, v in extra.items() if v is not None})
    return out


def _ai_extra(a: dict | None) -> dict:
    d = (a or {}).get("details") or {}
    if not a:
        return {}
    return {"model": d.get("model") or a.get("actor_id"), "cost_usd": d.get("cost_usd"),
            "tokens": [d.get("input_tokens") or 0, d.get("output_tokens") or 0], "latency_ms": d.get("latency_ms")}


def _signal_stage(a: dict, prev: str | None) -> str:
    det = str((a.get("details") or {}).get("detector") or "")
    if det == "guardrail_layer_a" or det.startswith("erp_layer_a"):
        return "code_checks"
    if det.startswith("guardrail"):
        return "guardrail"
    return "save" if det else (prev or "save")


def _split_attempts(trail: list[dict]) -> tuple[list[dict], list[dict]]:
    """(events of the latest intake attempt + intake + human + invoice-level events, earlier attempt events)."""
    starts = [i for i, a in enumerate(trail) if a["action"] == "PROCESSING_STARTED"]
    last = starts[-1] if starts else 0
    current, earlier = [], []
    for i, a in enumerate(trail):
        act = a["action"]
        if act in ("PROCESSING_STARTED", "PROCESSING_FINISHED", "DUPLICATE_SUBMISSION"):
            continue
        if i >= last or act in INVOICE_LEVEL or act in HUMAN_ACTIONS or act.startswith("INTAKE_"):
            current.append(a)
        else:
            earlier.append(a)
    return current, earlier


def build(record: dict, trail: list[dict], invoice: dict | None = None, *,
          agent_enabled: bool | None = None) -> dict:
    """record: processing_status, source_channel, record_type, guardrail_status, review_reason,
    processing_remarks, attempt_count. invoice: status, match_status, processing_status (or None)."""
    agent_on = settings.agent_enabled if agent_enabled is None else agent_enabled
    status = record.get("processing_status")
    channel = record.get("source_channel")
    current, earlier = _split_attempts(trail)
    by: dict[str, list[dict]] = {}
    prev_st = None
    for a in current:
        st = ACTION_STAGE.get(a["action"])
        if a["action"] == "GUARDRAIL_DECISION":
            d = a.get("details") or {}
            st = "code_checks" if d.get("decided_by") in ("LAYER_A", "INTAKE") else "guardrail"
        if a["action"] == "RISK_SIGNAL_RAISED":
            st = _signal_stage(a, prev_st)   # a signal belongs to the step that raised it
        if st:
            by.setdefault(st, []).append(a)
            if a["action"] != "RISK_SIGNAL_RAISED":
                prev_st = st
    # A retry keeps the guardrail result from the earlier attempt: borrow those stages.
    borrowed = set()
    if record.get("guardrail_status") == "PASSED":
        gr_stages = ("code_checks", "schema_match", "ai_screen", "ai_second", "guardrail")
        early: dict[str, list[dict]] = {}
        for a in earlier:
            st = ACTION_STAGE.get(a["action"])
            if a["action"] == "GUARDRAIL_DECISION":
                st = "code_checks" if (a.get("details") or {}).get("decided_by") in ("LAYER_A", "INTAKE") else "guardrail"
            if a["action"] == "RISK_SIGNAL_RAISED":
                st = _signal_stage(a, None)
            if st in gr_stages:
                early.setdefault(st, []).append(a)
        for st, evs in early.items():
            if not any(e.get("actor_type") != "HUMAN" for e in by.get(st, [])):
                by[st] = evs + by.get(st, [])
                borrowed.add(st)

    def last(st: str, action: str | None = None) -> dict | None:
        evs = [a for a in by.get(st, []) if (a["action"] == action if action else a["action"] != "RISK_SIGNAL_RAISED")]
        return evs[-1] if evs else None

    path = list(INTERNAL_PATH if channel == "INTERNAL" else EXTERNAL_PATH)
    if invoice is not None:
        path += INVOICE_PATH
    stages: dict[str, dict] = {}

    # ---- received
    ev = by.get("received", [])
    rej = last("received", "INTAKE_REJECTED")
    stages["received"] = (_stage("received", "exit", f"Rejected at intake: {(rej['details'] or {}).get('error', '')}", events=ev)
                          if rej else _stage("received", "passed", f"via {'ERP' if channel == 'INTERNAL' else 'External'} intake"
                                             + (f" · {(ev[-1]['details'] or {}).get('filename')}" if ev and (ev[-1].get('details') or {}).get('filename') else ""),
                                             events=ev))

    # ---- code checks (layer A)
    la = last("code_checks", "GUARDRAIL_LAYER_A")
    lad = last("code_checks", "GUARDRAIL_DECISION")
    if la or lad:
        d = (la or {}).get("details") or {}
        hard = [f.get("code") for f in d.get("hard", [])]
        soft = sorted({f.get("code") for f in d.get("soft", [])})
        if lad and (lad.get("details") or {}).get("decision") == "REJECT":
            stages["code_checks"] = _stage("code_checks", "exit", (lad["details"] or {}).get("reason", "Rejected by code checks"),
                                           events=by["code_checks"])
        elif hard:
            stages["code_checks"] = _stage("code_checks", "exit", f"Hard failures: {', '.join(map(_w, hard))}", events=by["code_checks"])
        elif soft:
            stages["code_checks"] = _stage("code_checks", "warning", f"Flags passed on to the AI screen: {', '.join(map(_w, soft))}"
                                           if channel != "INTERNAL" else f"Flags (ERP is not AI-screened): {', '.join(map(_w, soft))}",
                                           events=by["code_checks"])
        else:
            stages["code_checks"] = _stage("code_checks", "passed", "No findings", events=by["code_checks"])

    # ---- strict schema (ERP)
    sv = last("schema")
    if sv:
        d = sv.get("details") or {}
        stages["schema"] = (_stage("schema", "passed", f"Valid {_w(d.get('document_type'))}", events=by["schema"])
                            if d.get("valid") else
                            _stage("schema", "exit", "Invalid: " + "; ".join(f"{e.get('loc')}: {e.get('msg')}" for e in (d.get("errors") or [])[:3]),
                                   events=by["schema"]))

    # ---- schema match (external)
    sm = last("schema_match")
    if sm:
        d = sm.get("details") or {}
        if d.get("chosen_type"):
            txt = f"Fits the {_w(d['chosen_type'])} schema"
        elif d.get("matched_types"):
            txt = f"Fits several: {', '.join(map(_w, d['matched_types']))}; a model will classify"
        else:
            txt = "Fits no schema; a model will classify"
        stages["schema_match"] = _stage("schema_match", "passed", txt, events=by["schema_match"])

    # ---- AI screen / second look / guardrail decision
    gd = last("guardrail", "GUARDRAIL_DECISION")
    gdd = (gd or {}).get("details") or {}
    for key in ("ai_screen", "ai_second"):
        a = last(key)
        if a:
            d = a.get("details") or {}
            o = d.get("output") or {}
            if d.get("error"):
                stages[key] = _stage(key, "failed", f"Call failed: {_err(d['error'])}", events=by[key], **_ai_extra(a))
            else:
                verdict = o.get("verdict") or "done"
                conf = o.get("confidence")
                stages[key] = _stage(key, "passed", f"{_w(verdict).capitalize()}" + (f" (confidence {float(conf):.2f})" if conf is not None else "")
                                     + (f" · {o.get('summary') or o.get('reason')}" if o.get("summary") or o.get("reason") else ""),
                                     events=by[key], **_ai_extra(a))
    if "ai_second" not in stages and gd and gdd.get("escalated") is False:
        stages["ai_second"] = _stage("ai_second", "skipped", "Not needed: no code flags and Haiku was sure")
    human_g = [a for a in by.get("guardrail", []) if a["action"].startswith("GUARDRAIL_REVIEW_")]
    if gd or human_g:
        dec = gdd.get("decision")
        if human_g:
            h = human_g[-1]
            released = h["action"].endswith("RELEASE")
            note = (h.get("details") or {}).get("note", "")
            stages["guardrail"] = _stage("guardrail", "passed" if released else "exit",
                                         f"{'Released' if released else 'Rejected'} by {h.get('actor_id')}: “{note}”"
                                         + (f" (was: {_w(dec)})" if dec else ""), actor=PERSON, events=by["guardrail"],
                                         overridden_by=h.get("actor_id"))
        elif dec == "PASS":
            stages["guardrail"] = _stage("guardrail", "passed", gdd.get("reason") or "Passed", events=by["guardrail"])
        elif dec == "REJECT":
            stages["guardrail"] = _stage("guardrail", "exit", f"Rejected: {gdd.get('reason', '')}", events=by["guardrail"])
        else:
            stages["guardrail"] = _stage("guardrail", "held" if status == "REVIEW_REQUIRED" else "warning",
                                         f"Held for a person: {gdd.get('reason', 'unsure')}", events=by["guardrail"])

    # ---- classify / extract / verify
    cl = last("classify", "CLASSIFIED")
    cllm = last("classify", "CLASSIFICATION_LLM")
    if cl or cllm:
        d = (cl or {}).get("details") or {}
        llm_used = cllm is not None
        if cllm and ((cllm.get("details") or {}).get("error")) and not cl:
            stages["classify"] = _stage("classify", "held" if status == "REVIEW_REQUIRED" else "exit",
                                        f"Classification call failed: {_err(cllm['details']['error'])}", actor=AI,
                                        events=by["classify"], **_ai_extra(cllm))
        else:
            method = d.get("method") or ""
            dt = d.get("document_type")
            txt = (f"{_w(dt).capitalize()} by {'a model' if llm_used else 'schema'}"
                   + (f" (confidence {float(d['confidence']):.2f})" if d.get("confidence") is not None else "")
                   + (f" · {d['reason']}" if d.get("reason") else ""))
            irrelevant = status == "IRRELEVANT"
            stages["classify"] = _stage("classify", "exit" if irrelevant else "passed",
                                        "Not a business document: kept for audit only" if irrelevant else txt,
                                        actor=AI if llm_used else CODE, events=by["classify"],
                                        **(_ai_extra(cllm) if llm_used else {}))
            if "LLM_EXTRACTION" not in method and "extract" not in by:
                stages["extract"] = _stage("extract", "skipped", "Not needed: the document matched a schema exactly")
    ex = last("extract")
    if ex:
        d = ex.get("details") or {}
        stages["extract"] = (_stage("extract", "held" if status == "REVIEW_REQUIRED" else "exit",
                                    f"Call failed: {_err(d['error'])}", events=by["extract"], **_ai_extra(ex))
                             if d.get("error") else _stage("extract", "passed", "Fields mapped to Orvane's format",
                                                           events=by["extract"], **_ai_extra(ex)))
    vf = last("verify")
    if vf:
        d = vf.get("details") or {}
        probs = d.get("problems") or d.get("errors") or []
        stages["verify"] = (_stage("verify", "held", "Not found in the original: " + ", ".join(
            str(p.get("field") or p.get("loc")) for p in probs[:6]), events=by["verify"])
            if probs else _stage("verify", "passed", "Every amount and ID was found in the original", events=by["verify"]))

    # ---- save
    sv_ev = by.get("save", [])
    if sv_ev:
        main = next((a for a in reversed(sv_ev) if a["action"] != "RISK_SIGNAL_RAISED"), None)
        extra = {}
        if main is not None:
            d = main.get("details") or {}
            act = main["action"]
            if act == "PERSISTED":
                stages["save"] = _stage("save", "passed", d.get("remarks", "Saved"), events=sv_ev, **extra)
            elif act == "HELD_FOR_REVIEW":
                stages["save"] = _stage("save", "held", f"Held: {REASON.get(d.get('review_reason'), _w(d.get('review_reason')))}. "
                                        f"{d.get('remarks', '')}", events=sv_ev, **extra)
            elif act == "DEPENDENCY_WAIT":
                stages["save"] = _stage("save", "waiting", f"Waiting for {d.get('missing')} (queued); retry in {d.get('retry_in_seconds')} s",
                                        events=sv_ev, **extra)
            elif act == "DEPENDENCY_MISSING":
                stages["save"] = _stage("save", "exit", f"Missing {d.get('missing')}: never sent. Send it first, then reprocess.",
                                        events=sv_ev, **extra)
            elif act in ("PERSIST_FAILED", "PIPELINE_ERROR"):
                stages["save"] = _stage("save", "exit", f"Could not save: {d.get('error', '')}", events=sv_ev, **extra)
    elif status in ("PROCESSED",) and "classify" in stages and channel == "EXTERNAL":
        stages["save"] = _stage("save", "passed", record.get("processing_remarks") or "Stored")

    # ---- invoice: match / agent / check / proposal / decision
    if invoice is not None:
        m = last("match", "INVOICE_MATCHED")
        fail = last("match", "INVOICE_PROCESSING_FAILED")
        if fail and (not m or fail["created_at"] > m["created_at"]):
            stages["match"] = _stage("match", "exit", f"Error: {(fail.get('details') or {}).get('error', '')}", events=by["match"])
        elif m:
            d = m.get("details") or {}
            o = d.get("outcome")
            if o == "CLEAN":
                stages["match"] = _stage("match", "passed", "Clean three-way match: every check passed", events=by["match"])
            elif o == "AWAITING_RECEIPT":
                stages["match"] = _stage("match", "waiting", "Nothing received yet: matched again when the goods receipt arrives",
                                         events=by["match"])
            else:
                fc = d.get("failed_checks") or []
                stages["match"] = _stage("match", "warning", f"{len(fc)} exception(s): {', '.join(map(_w, fc))}",
                                         events=by["match"], failed_checks=fc)
        elif invoice.get("processing_status") in ("PENDING", "MATCHING"):
            stages["match"] = _stage("match", "running", "Matching now")
        # find the PO: only when the latest match could not find one, or after a PO was linked
        cand_ev, link_ev = last("find_po", "PO_CANDIDATES_FOUND"), last("find_po", "INVOICE_PO_LINKED")
        no_po = "PO_FOUND" in ((m or {}).get("details") or {}).get("failed_checks", [])
        if no_po and cand_ev and (not link_ev or cand_ev["created_at"] > link_ev["created_at"]):
            d = cand_ev.get("details") or {}
            cs = d.get("candidates") or []
            if cs:
                best = cs[0]
                txt = (f"{len(cs)} possible PO(s); best {best['po_number']} (score {best['score']:.2f}"
                       + (", a strong match" if d.get("strength") == "STRONG" else "") + "). A person links one.")
            else:
                txt = f"No likely PO found ({d.get('searched') or 'nothing to search'}). A person enters the PO."
            stages["find_po"] = _stage("find_po", "warning", txt, events=by["find_po"], candidates=len(cs))
        elif no_po:
            stages["find_po"] = _stage("find_po", "pending", "Not searched yet: matched again to search")
        elif link_ev:
            d = link_ev.get("details") or {}
            person = link_ev.get("actor_type") == "HUMAN"
            how = f"by {link_ev.get('actor_id')}" if person else "automatically: the PO named on the invoice arrived"
            sc = d.get("candidate_score")
            stages["find_po"] = _stage("find_po", "passed", f"Linked to {d.get('po_number')} {how}"
                                       + (f" (candidate score {sc:.2f})" if sc is not None else " (not among the candidates)")
                                       + f"; {len(d.get('lines_mapped') or [])} line(s) mapped", events=by["find_po"],
                                       actor=PERSON if person else None)
        elif "match" in stages:
            stages["find_po"] = _stage("find_po", "skipped", "Not needed: the invoice names a PO that is in the ERP")
        if invoice.get("processing_status") == "AGENT_RUNNING":
            stages["agent"] = _stage("agent", "running", "Investigating now")

        clean = (invoice.get("match_status") == "CLEAN")
        ag = last("agent")
        if ag:
            d = ag.get("details") or {}
            o = d.get("output") or {}
            stages["agent"] = (_stage("agent", "failed", f"No recommendation: {_err(d['error'])}", events=by["agent"], **_ai_extra(ag))
                               if d.get("error") and not o else
                               _stage("agent", "passed", f"Proposes: {ACTION_TEXT.get(o.get('action'), _w(o.get('action')))}"
                                      + (f" · {o['summary']}" if o.get("summary") else "")
                                      + f" · {d.get('tool_calls', 0)} tool call(s)", events=by["agent"], **_ai_extra(ag)))
        elif "match" in stages and stages["match"]["status"] in ("passed", "warning"):
            stages["agent"] = _stage("agent", "skipped", "Not needed: clean three-way match" if clean
                                     else "Turned off (AGENT_ENABLED=false): the case goes to a person as is" if not agent_on
                                     else "Not run")
        ac = last("agent_check")
        if ac:
            d = ac.get("details") or {}
            stages["agent_check"] = (_stage("agent_check", "passed", f"Accepted: {_w(d.get('label'))}", events=by["agent_check"])
                                     if d.get("passed") else
                                     _stage("agent_check", "warning", "Refused: " + " ".join(d.get("failures") or []),
                                            events=by["agent_check"]))
        elif stages.get("agent", {}).get("status") == "skipped":
            stages["agent_check"] = _stage("agent_check", "skipped", "No agent output to check")
        pr = last("proposal")
        if pr:
            d = pr.get("details") or {}
            who = "Code" if d.get("decided_by") == "CODE" else "Agent"
            lbl = {"THREE_WAY_MATCH": "three-way match", "RECOMMENDED": "recommended", "NEEDS_PERSON": "needs a person"}
            txt = (f"{who}: no automatic proposal; a person decides" if d.get("action") == "NEEDS_HUMAN" else
                   f"{who} proposes {ACTION_TEXT.get(d.get('action'), _w(d.get('action')))}"
                   + (f" · ₹{d['amount']}" if d.get("amount") else "")
                   + f" ({lbl.get(d.get('review_label'), _w(d.get('review_label')))})")
            stages["proposal"] = _stage("proposal", "passed", txt,
                                        actor=AI if who == "Agent" else CODE, events=by["proposal"])

    # ---- person
    hum = by.get("decision", [])
    inv_status = (invoice or {}).get("status")
    if invoice is not None:
        final = next((a for a in reversed(hum) if a["action"] in ("PROPOSAL_APPROVED", "PROPOSAL_REJECTED", "INVOICE_SUPERSEDED")), None)
        if final and inv_status in ("APPROVED", "REJECTED", "SUPERSEDED", "PAYMENT_RELEASED"):
            d = final.get("details") or {}
            ok = final["action"] == "PROPOSAL_APPROVED"
            stages["decision"] = _stage("decision", "passed" if ok else "exit",
                                        (f"Approved by {final.get('actor_id')}: {ACTION_TEXT.get(d.get('action'), _w(d.get('action')))}"
                                         + (f" · ₹{d['amount']}" if d.get("amount") else "") if ok
                                         else f"{'Rejected' if final['action'] == 'PROPOSAL_REJECTED' else 'Superseded'} by {final.get('actor_id')}")
                                        + (f" · “{d['note']}”" if d.get("note") else ""), events=hum)
        elif "proposal" in stages or inv_status in ("AWAITING_APPROVAL", "ON_HOLD", "AWAITING_CORRECTION"):
            lastnote = hum[-1] if hum else None
            txt = {"AWAITING_APPROVAL": "Waiting for a person to approve or reject",
                   "ON_HOLD": f"On hold: {invoice.get('hold_reason') or ''}",
                   "AWAITING_CORRECTION": "Waiting for a credit note or corrected invoice"}.get(inv_status, "Waiting for a person")
            if lastnote:
                txt += f" · last action: {HUMAN_TEXT.get(lastnote['action'], _w(lastnote['action']))} by {lastnote.get('actor_id')}"
            stages["decision"] = _stage("decision", "held", txt, events=hum)
    elif hum or status == "REVIEW_REQUIRED":
        path = path + ["decision"]
        if status == "REVIEW_REQUIRED":
            stages["decision"] = _stage("decision", "held", f"Waiting for a person: {REASON.get(record.get('review_reason'), _w(record.get('review_reason')))}",
                                        events=hum)
        else:
            h = hum[-1]
            d = h.get("details") or {}
            stages["decision"] = _stage("decision", "passed", f"{_w(h['action']).capitalize()} by {h.get('actor_id')}"
                                        + (f" · “{d['note']}”" if d.get("note") else ""), events=hum)

    # ---- fill the gaps, find where it stopped
    # A record written straight to the database (tests, demos) has no intake entries beyond "received".
    intake = set(INTERNAL_PATH if channel == "INTERNAL" else EXTERNAL_PATH) - {"received"}
    direct = invoice is not None and not any(a["action"] == "PROCESSING_STARTED" for a in trail) \
        and not any(stages.get(k) for k in intake)
    stop_idx = next((i for i, k in enumerate(path) if stages.get(k, {}).get("status") in ("exit", "held", "waiting", "running")), None)
    in_flight = status in ("PENDING", "PROCESSING") or (invoice or {}).get("processing_status") in ("PENDING", "MATCHING", "AGENT_RUNNING")
    out = []
    for i, key in enumerate(path):
        st = stages.get(key)
        if st is None and direct and key in intake:
            st = _stage(key, "skipped", "Inserted directly: no intake entry")
            st["direct"] = True
        later_ran = any(stages.get(k) and stages[k].get("events") for k in path[i + 1:])
        if st is None and later_ran and key not in ("extract", "verify", "ai_second", "find_po", "agent", "agent_check"):
            st = _stage(key, "skipped", "No audit entry for this step (the record was inserted directly, e.g. by a test)")
        if st is None:
            if stop_idx is not None and i > stop_idx:
                st = _stage(key, "not_reached", "")
            elif in_flight:
                st = _stage(key, "running" if not any(s["status"] == "running" for s in out) else "pending",
                            "In progress" if not any(s["status"] == "running" for s in out) else "")
            elif key in ("verify",) and record.get("record_type") not in ("INVOICE", "EMAIL"):
                st = _stage(key, "skipped", "Only invoices and emails are extracted and verified")
            elif key == "extract":
                st = _stage(key, "skipped", "Not needed")
            else:
                st = _stage(key, "not_reached" if stop_idx is not None or status in ("REJECTED", "FAILED", "REVIEW_REQUIRED", "IRRELEVANT") else "skipped", "")
        elif stop_idx is not None and i > stop_idx and st["status"] not in ("skipped",) and not (key == "decision" and st["status"] == "held"):
            # Events from a stage after the stop point belong to an earlier attempt: show them as history.
            st = {**st, "status": "not_reached", "summary": f"(earlier attempt) {st['summary']}"}
        if key in borrowed:
            st["note"] = "Result kept from an earlier attempt"
        out.append(st)

    # Risk signals raised at each stage.
    for st in out:
        sigs = [(a.get("details") or {}) for a in by.get(st["key"], []) if a["action"] == "RISK_SIGNAL_RAISED"]
        if sigs and st["status"] != "not_reached":
            st["signals"] = [{"code": g.get("signal_code"), "severity": g.get("severity"), "explanation": g.get("explanation")}
                             for g in sigs]

    # Durations: time since the previous stage that has a timestamp.
    prev = next((s["started_at"] for s in out if s.get("started_at")), None)
    for s in out:
        if s.get("at") and prev:
            try:
                s["duration_ms"] = max(0, int((datetime.fromisoformat(s["at"]) - datetime.fromisoformat(prev)).total_seconds() * 1000))
            except ValueError:
                pass
            prev = s["at"]

    stop = out[stop_idx] if stop_idx is not None else None
    ai_cost = sum(float(s.get("cost_usd") or 0) for s in out)
    ai_calls = []
    for s in out:
        if s["actor"] != AI or s["status"] in ("skipped", "not_reached", "pending") or not s.get("events"):
            continue
        err = next(((e.get("details") or {}).get("error") for e in reversed(s["events"]) if (e.get("details") or {}).get("error")), None)
        ai_calls.append({"stage": s["key"], "label": s["label"], "model": s.get("model"), "cost_usd": s.get("cost_usd"),
                         "ok": s["status"] != "failed", "reason": _err(err) if s["status"] == "failed" else None})
    checkpoints = _checkpoints(out, channel, status, invoice is not None)
    return {
        "channel": channel,
        "checkpoints": checkpoints,
        "stopped_cp": next((c["key"] for c in checkpoints if c["status"] in _RANK), None),
        "stages": out,
        "stopped_at": stop["key"] if stop else None,
        "stop_kind": stop["status"] if stop else None,
        "outcome": ("Rejected" if stop and stop["status"] == "exit" and status == "REJECTED"
                    else "Failed" if stop and stop["status"] == "exit" and status == "FAILED"
                    else "Irrelevant" if status == "IRRELEVANT"
                    else "Waiting for a person" if stop and stop["status"] == "held"
                    else "Waiting" if stop and stop["status"] == "waiting"
                    else "In progress" if in_flight
                    else "Approved" if inv_status == "APPROVED"
                    else "Rejected" if inv_status == "REJECTED"
                    else "Completed"),
        "ai_steps": sum(1 for s in out if s["actor"] == AI and s["status"] not in ("skipped", "not_reached", "pending")),
        "ai_cost_usd": round(ai_cost, 6),
        "ai_calls": ai_calls,
        "direct_insert": direct,
        "since": (stop or {}).get("at"),
        "attempts": record.get("attempt_count"),
    }


def _short_model(m: str | None) -> str:
    m = str(m or "").lower()
    return next((n.capitalize() for n in ("haiku", "sonnet", "opus", "fable") if n in m), "AI")


def _checkpoints(out: list[dict], channel: str | None, status: str | None, is_invoice: bool) -> list[dict]:
    """Group the stages into the checkpoints the map shows, with the routes out of each one."""
    byk = {s["key"]: s for s in out}
    stop_word = {"REJECTED": "Rejected", "FAILED": "Failed", "IRRELEVANT": "Not a business document"}.get(status or "", "Stopped")
    cps = []
    for key, label, members in CHECKPOINTS:
        steps = [byk[m] for m in members if m in byk]
        if not steps or (key == "decide" and not is_invoice):
            continue
        ran = [s for s in steps if s["status"] not in _UNUSED]
        hot = next((s for r in _RANK for s in steps if s["status"] == r), None)
        if hot:
            st, decider = hot["status"], hot
        elif ran:
            decider = ran[-1]
            st = decider["status"]
            if st == "passed" and any(s["status"] == "failed" for s in ran):
                st = "warning"
            if st == "failed":
                st = "warning"
        else:
            decider = next((s for s in steps if s.get("summary")), steps[0])
            st = "pending" if any(s["status"] == "pending" for s in steps) else \
                "skipped" if all(s["status"] == "skipped" for s in steps) else "not_reached"
        ai = [s for s in ran if s["actor"] == AI and s.get("events")]
        models = list(dict.fromkeys(_short_model(s.get("model")) for s in ai))
        person = any(s["actor"] == PERSON and s["status"] not in _UNUSED for s in steps)
        nominal = AI if key == "agent" or (key == "guardrail" and channel != "INTERNAL") else PERSON if key == "decide" else CODE
        actor = AI if ai else PERSON if key == "decide" else (CODE if ran else nominal)
        who = (" · ".join(models) if models else "person" if key == "decide"
               else "code" if ran or nominal == CODE else "Haiku · Opus" if key == "guardrail" else "AI")
        cp = {"key": key, "label": label, "status": st, "actor": actor, "who": who,
              "ai_failed": any(s["status"] == "failed" for s in ai) or any(s.get("events") and s["actor"] == AI
                                                                          and any((e.get("details") or {}).get("error") for e in s["events"]) for s in ran),
              "cost_usd": round(sum(float(s.get("cost_usd") or 0) for s in ai), 6) or None,
              "summary": decider.get("summary") or "", "at": next((s["at"] for s in reversed(steps) if s.get("at")), None),
              "steps": [s["key"] for s in steps], "step_labels": {s["key"]: STEP_LABEL.get(s["key"], s["label"]) for s in steps},
              "signals": [g for s in steps for g in (s.get("signals") or []) if g.get("severity") == "HIGH"],
              "branches": []}
        br = cp["branches"]
        if key == "guardrail":
            g = byk.get("guardrail") or {}
            br.append({"kind": "exit", "label": "Rejected", "taken": st == "exit"})
            if channel != "INTERNAL":
                br.append({"kind": "pause", "label": "Held for a person", "taken": st == "held" or bool(g.get("overridden_by")),
                           "note": f"released by {g['overridden_by']}" if g.get("overridden_by") and st != "exit" else None})
        elif key == "match":
            ag = byk.get("agent") or {}
            clean = ag.get("status") == "skipped" and str(ag.get("summary", "")).startswith("Not needed: clean")
            br.append({"kind": "shortcut", "label": "Clean: no agent needed", "taken": clean})
            if st in ("held", "waiting"):
                br.append({"kind": "pause", "label": "Waiting for goods" if st == "waiting" else "Held for a person", "taken": True})
        elif key == "agent" and (byk.get("agent_check") or {}).get("status") == "warning":
            br.append({"kind": "shortcut", "label": "Proposal refused by code", "taken": True})
        if key not in ("guardrail", "match"):
            if st == "exit":
                br.append({"kind": "exit", "label": stop_word if key != "decide" else "Rejected", "taken": True})
            elif st == "held" and key != "decide":
                br.append({"kind": "pause", "label": "Held for a person", "taken": True})
            elif st == "waiting":
                br.append({"kind": "pause", "label": "Waiting", "taken": True})
        cps.append(cp)
    return cps


async def for_record(s: AsyncSession, record_id: UUID, trail: list[dict] | None = None) -> dict | None:
    from app.models import IncomingRecord, Invoice
    from app.repositories.records import audit_trail

    rec = await s.get(IncomingRecord, record_id)
    if rec is None:
        return None
    if trail is None:
        trail = await audit_trail(s, record_id)
    inv = (await s.execute(select(Invoice).where(Invoice.source_record_id == record_id)
                           .order_by(Invoice.created_at.desc()).limit(1))).scalar_one_or_none()
    return build(
        {"processing_status": rec.processing_status, "source_channel": rec.source_channel, "record_type": rec.record_type,
         "guardrail_status": rec.guardrail_status, "review_reason": rec.review_reason,
         "processing_remarks": rec.processing_remarks, "attempt_count": rec.attempt_count},
        trail,
        {"status": inv.status, "match_status": inv.match_status, "processing_status": inv.processing_status,
         "hold_reason": inv.hold_reason} if inv is not None else None,
    )
