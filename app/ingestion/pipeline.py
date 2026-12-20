"""Per-record pipeline, run by the worker after a record is claimed.

EXTERNAL: Layer A -> schema match -> Layer B (Haiku, then Opus if needed)
          -> classification (LLM only if no single schema matched) -> extract & verify -> persist
INTERNAL: Layer A -> strict schema validation -> persist (no LLM)

Every step commits its own audit row(s) immediately, so the dashboard timeline is live.
The final write of business data happens in one transaction per record.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from app.config import settings
from app.database import AsyncSessionLocal
from app.ingestion.classification import llm_classifier
from app.ingestion.classification.schema_matcher import match_external, validate_internal
from app.ingestion.evidence import verify_extraction
from app.ingestion.guardrail.llm_check import PASS, REJECT, run_layer_b
from app.ingestion.guardrail.rules import LayerAResult, run_layer_a
from app.ingestion.persistence import handlers
from app.llm.client import LLMCall
from app.models import IncomingRecord
from app.repositories import audit, records as records_repo, signals as signals_repo
from app.repositories.signals import SignalSpec
from app.schemas.documents import (
    DOC_MODELS, EXTERNAL_PERSIST_TYPES, INTERNAL_TYPES, MASTER_DATA_TYPES,
)

log = logging.getLogger(__name__)

VALID_RECORD_TYPES = set(DOC_MODELS) | {"UNKNOWN"}
INJECTION_HARD_CODES = {"SCRIPT_TAG", "HTML_EVENT_HANDLER", "JAVASCRIPT_URL", "BIDI_OVERRIDE"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Run:
    """State of one record's pass through the pipeline."""

    def __init__(self, rec: IncomingRecord):
        self.record_id: UUID = rec.record_id
        self.trace_id: str = rec.trace_id or str(rec.record_id)
        self.channel: str = rec.source_channel
        self.doc: Any = rec.raw_payload
        self.attempt: int = rec.attempt_count
        self.guardrail_status: str = rec.guardrail_status
        self.guardrail_details: dict = dict(rec.guardrail_details or {})
        self.classification_details: dict = dict(rec.classification_details or {})
        self.overrides: dict = dict(rec.review_details or {})

    async def step(self, *, audits: list[dict] | None = None, signals: list[SignalSpec] | None = None,
                   **fields) -> None:
        """Update the record and write audit rows / signals in one short transaction."""
        async with AsyncSessionLocal() as s:
            rec = await s.get(IncomingRecord, self.record_id, with_for_update=True)
            for key, value in fields.items():
                setattr(rec, key, value)
            for a in audits or []:
                audit.add(s, record_id=self.record_id, trace_id=self.trace_id, **a)
            for spec in signals or []:
                signals_repo.add(s, self.record_id, spec, self.trace_id)
            if signals:
                await signals_repo.refresh_risk_level(s, self.record_id)
            await s.commit()

    async def finish(self, status: str, remarks: str, *, audits: list[dict] | None = None,
                     signals: list[SignalSpec] | None = None, **fields) -> None:
        final = [{"action": "PROCESSING_FINISHED", "details": {"status": status, "remarks": remarks}}]
        await self.step(audits=(audits or []) + final, signals=signals, processing_status=status,
                        processing_remarks=remarks[:4000], processed_at=_now(), next_attempt_at=None, **fields)


def _llm_audit(call: LLMCall, action: str) -> dict:
    return {"action": action, "actor_type": audit.AI_AGENT, "actor_id": call.model, "details": call.audit_details()}


# --- entry point ---------------------------------------------------------------------


async def process_record(record_id: UUID) -> None:
    async with AsyncSessionLocal() as s:
        rec = await s.get(IncomingRecord, record_id)
        if rec is None or rec.processing_status != "PROCESSING":
            return
        rec.attempt_count += 1
        run = Run(rec)
        audit.add(s, action="PROCESSING_STARTED", record_id=record_id, trace_id=run.trace_id,
                  details={"attempt": run.attempt, "channel": run.channel})
        await s.commit()
    try:
        if run.channel == "INTERNAL":
            await _internal(run)
        else:
            await _external(run)
    except Exception as exc:  # never leave a record stuck in PROCESSING
        log.exception("Pipeline error for record %s", record_id)
        await run.finish("FAILED", f"Unexpected pipeline error: {type(exc).__name__}: {exc}",
                         audits=[{"action": "PIPELINE_ERROR", "details": {"error": f"{type(exc).__name__}: {exc}"}}])


# --- INTERNAL (ERP) ------------------------------------------------------------------


async def _internal(run: Run) -> None:
    layer_a = run_layer_a(run.doc, "INTERNAL")
    run.guardrail_details = {"layer_a": layer_a.to_dict()}
    await run.step(audits=[{"action": "GUARDRAIL_LAYER_A", "details": layer_a.to_dict()}],
                   guardrail_details=run.guardrail_details)
    if not layer_a.passed:
        await _reject_layer_a(run, layer_a)
        return

    doc_type, instance, errors = validate_internal(run.doc)
    record_type = doc_type if doc_type in VALID_RECORD_TYPES else "UNKNOWN"
    run.classification_details = {"method": "STRICT_SCHEMA", "document_type": doc_type, "errors": errors}
    await run.step(audits=[{"action": "SCHEMA_VALIDATION",
                            "details": {"document_type": doc_type, "valid": not errors, "errors": errors}}],
                   classification_details=run.classification_details, record_type=record_type)
    if errors:
        summary = "; ".join(f"{e['loc']}: {e['msg']}" for e in errors[:5])
        await run.finish("FAILED", f"ERP schema validation failed: {summary}")
        return

    decision = {"decision": PASS, "decided_by": "LAYER_A",
                "reason": "ERP channel: code checks only (no LLM screen on trusted feed)"}
    run.guardrail_details["decision"] = decision
    extra: list[SignalSpec] = []
    if layer_a.soft:
        codes = sorted({f.code for f in layer_a.soft})
        extra.append(SignalSpec(
            "PROMPT_INJECTION_ATTEMPT", "LOW",
            f"ERP data has code flags ({', '.join(codes)}). ERP free text is not LLM-screened (accepted risk).",
            "erp_layer_a_soft_flags", evidence={"findings": layer_a.to_dict()["soft"][:10]}))
    await run.step(audits=[{"action": "GUARDRAIL_DECISION", "details": decision}],
                   guardrail_status="PASSED", guardrail_details=run.guardrail_details)
    await _persist(run, record_type, handlers.INTERNAL_HANDLERS[doc_type], instance, extra)


# --- EXTERNAL ---------------------------------------------------------------------------


async def _reject_layer_a(run: Run, layer_a: LayerAResult) -> None:
    codes = sorted({f.code for f in layer_a.hard})
    decision = {"decision": REJECT, "decided_by": "LAYER_A", "reason": f"Hard code checks failed: {', '.join(codes)}"}
    run.guardrail_details["decision"] = decision
    sigs = []
    if set(codes) & INJECTION_HARD_CODES:
        sigs.append(SignalSpec("PROMPT_INJECTION_ATTEMPT", "HIGH",
                               f"Rejected by code checks: {', '.join(sorted(set(codes) & INJECTION_HARD_CODES))}.",
                               "guardrail_layer_a",
                               evidence={"findings": [f for f in layer_a.to_dict()["hard"]][:10]}))
    await run.finish("REJECTED", decision["reason"],
                     audits=[{"action": "GUARDRAIL_DECISION", "details": decision}], signals=sigs,
                     guardrail_status="FAILED", guardrail_details=run.guardrail_details)


async def _external(run: Run) -> None:
    layer_a = run_layer_a(run.doc, "EXTERNAL")
    guardrail_done = run.guardrail_status == "PASSED"  # retry, or released by a person
    if not guardrail_done:
        run.guardrail_details = {"layer_a": layer_a.to_dict()}
        await run.step(audits=[{"action": "GUARDRAIL_LAYER_A", "details": layer_a.to_dict()}],
                       guardrail_details=run.guardrail_details)
        if not layer_a.passed:
            await _reject_layer_a(run, layer_a)
            return

    match = match_external(run.doc)
    await run.step(audits=[{"action": "SCHEMA_MATCH", "details": match.to_dict()}])

    if not guardrail_done:
        outcome, s1, s2 = await run_layer_b(document=run.doc, doc_type=match.chosen_type,
                                            removed_keys=match.removed_keys, layer_a=layer_a,
                                            trace_id=run.trace_id, record_id=str(run.record_id))
        run.guardrail_details.update({
            "stage1": s1.audit_details(), "stage2": s2.audit_details() if s2 else None,
            "decision": outcome.to_dict(), "scope": s1.extra.get("scope"),
        })
        audits = [_llm_audit(s1, "GUARDRAIL_STAGE1")]
        if s2:
            audits.append(_llm_audit(s2, "GUARDRAIL_STAGE2"))
        audits.append({"action": "GUARDRAIL_DECISION", "details": {
            **outcome.to_dict(),
            "explanation": (f"Escalated to stage 2: {outcome.escalation_reason}" if outcome.escalated
                            else "Not escalated: no code flags and stage 1 PASS above the confidence threshold"),
        }})
        sigs = []
        if outcome.signal_severity:
            sigs.append(SignalSpec(
                "PROMPT_INJECTION_ATTEMPT", outcome.signal_severity, outcome.reason, f"guardrail_{outcome.decided_by.lower()}",
                source="LLM", evidence={"verified_suspicions": outcome.verified_suspicions,
                                        "unverified_suspicions": outcome.unverified_suspicions,
                                        "layer_a_soft": [f["code"] for f in layer_a.to_dict()["soft"]]}))
        if outcome.decision == REJECT:
            await run.finish("REJECTED", f"Guardrail: {outcome.reason}", audits=audits, signals=sigs,
                             guardrail_status="FAILED", guardrail_details=run.guardrail_details)
            return
        if outcome.decision != PASS:
            await run.finish("REVIEW_REQUIRED", f"Guardrail: {outcome.reason}", audits=audits, signals=sigs,
                             guardrail_details=run.guardrail_details, review_reason="GUARDRAIL_UNCERTAIN",
                             record_type=match.chosen_type or "UNKNOWN",
                             review_details={"held_because": outcome.reason, "guardrail": outcome.to_dict(),
                                             "escalation_reason": outcome.escalation_reason})
            return
        await run.step(audits=audits, signals=sigs, guardrail_status="PASSED", guardrail_details=run.guardrail_details)

    # --- classification -----------------------------------------------------------
    doc_type, instance, method, notes = await _classify(run, match)
    if doc_type is None:
        return  # _classify already finished the record
    if doc_type == "IRRELEVANT":
        await run.finish("IRRELEVANT", "Not a business document; raw payload kept for audit", record_type="UNKNOWN")
        return

    if doc_type in EXTERNAL_PERSIST_TYPES:
        if instance is None:
            return  # extraction failed; already finished
        problems = [p for p in verify_extraction(instance, run.doc)
                    if p["field"].split(".")[0].split("[")[0] not in notes]
        await run.step(audits=[{"action": "EXTRACTION_VERIFIED", "details": {
            "method": method, "problems": problems, "pipeline_filled": notes}}])
        if problems:
            fields = ", ".join(p["field"] for p in problems[:8])
            await run.finish("REVIEW_REQUIRED", f"Extracted values not found in the payload: {fields}",
                             record_type=doc_type, review_reason="EXTRACTION_INCOMPLETE",
                             review_details={"held_because": f"Values not found in payload: {fields}",
                                             "problems": problems})
            return
        await _persist(run, doc_type, handlers.EXTERNAL_HANDLERS[doc_type], instance, [])
    elif doc_type in MASTER_DATA_TYPES or doc_type == "CONTRACT_AMENDMENT":
        await _persist(run, doc_type, lambda ctx, inst: handlers.external_master_data(ctx, doc_type, inst),
                       instance, [])
    else:  # PO / GR / CONTRACT from outside: evidence only
        await run.finish("PROCESSED", f"{doc_type} received on the external channel: stored as evidence only "
                                      f"(POs, GRs and contracts come from the ERP feed)", record_type=doc_type)


async def _classify(run: Run, match) -> tuple[str | None, Any, str, dict]:
    """Returns (document type or None if the record was finished, instance, method, pipeline notes)."""
    cached = run.classification_details
    if cached.get("resolved_type") and cached.get("document") is not None:
        doc_type = cached["resolved_type"]
        instance = DOC_MODELS[doc_type].model_validate(cached["document"]) if doc_type in DOC_MODELS else None
        return doc_type, instance, cached.get("method", "CACHED"), cached.get("pipeline_filled", {})

    details: dict = {"schema_match": match.to_dict()}
    if match.chosen_type:
        doc_type, method, instance = match.chosen_type, "SCHEMA", match.instance
        details.update(method=method, resolved_type=doc_type, reason="matched exactly one schema"
                       if len(match.matched_types) == 1 else f"document_type hint {match.hint} matched its schema")
    else:
        call = await llm_classifier.classify(run.doc, match.matched_types, trace_id=run.trace_id,
                                             record_id=str(run.record_id))
        details["llm"] = call.audit_details()
        if not call.ok:
            await run.finish("REVIEW_REQUIRED", f"Classification failed: {call.error}",
                             audits=[_llm_audit(call, "CLASSIFICATION_LLM")], classification_details=details,
                             review_reason="EXTRACTION_INCOMPLETE",
                             review_details={"held_because": f"LLM classification failed: {call.error}"})
            return None, None, "LLM", {}
        doc_type, method = call.parsed.document_type, "LLM"
        details.update(method=method, resolved_type=doc_type, confidence=call.parsed.confidence,
                       reason=call.parsed.reason)
        await run.step(audits=[_llm_audit(call, "CLASSIFICATION_LLM")])
        instance = match.instances[doc_type][0] if doc_type in match.instances else None

    notes: dict = {}
    if doc_type in EXTERNAL_PERSIST_TYPES and instance is None:
        call = await llm_classifier.extract(run.doc, doc_type, trace_id=run.trace_id, record_id=str(run.record_id))
        details["extraction"] = call.audit_details()
        if not call.ok:
            await run.finish("REVIEW_REQUIRED", f"Extraction failed: {call.error}",
                             audits=[_llm_audit(call, "EXTRACTION_LLM")], classification_details=details,
                             record_type=doc_type, review_reason="EXTRACTION_INCOMPLETE",
                             review_details={"held_because": f"LLM extraction failed: {call.error}"})
            return None, None, method, {}
        instance, errors, notes = llm_classifier.to_document(
            call.parsed, doc_type, fallback_id=f"generated-{run.record_id}", fallback_time=_now().isoformat())
        await run.step(audits=[_llm_audit(call, "EXTRACTION_LLM")])
        method = f"{method}+LLM_EXTRACTION"
        details.update(method=method, pipeline_filled=notes)
        if instance is None:
            fields = ", ".join(e["loc"] for e in errors[:8])
            await run.finish("REVIEW_REQUIRED", f"Extracted {doc_type} is incomplete or invalid: {fields}",
                             audits=[{"action": "EXTRACTION_VERIFIED", "details": {"errors": errors}}],
                             classification_details=details, record_type=doc_type,
                             review_reason="EXTRACTION_INCOMPLETE",
                             review_details={"held_because": f"Missing or invalid fields: {fields}", "errors": errors})
            return None, None, method, {}

    if instance is not None:
        details["document"] = instance.model_dump(mode="json", by_alias=True)
    run.classification_details = details
    record_type = doc_type if doc_type in VALID_RECORD_TYPES else "UNKNOWN"
    await run.step(audits=[{"action": "CLASSIFIED", "details": {
        "document_type": doc_type, "method": method, "reason": details.get("reason"),
        "confidence": details.get("confidence")}}],
        classification_details=details, record_type=record_type)
    return doc_type, instance, method, notes


# --- persistence (one transaction) ---------------------------------------------------------


async def _persist(run: Run, doc_type: str, handler, instance, extra_signals: list[SignalSpec]) -> None:
    record_type = doc_type if doc_type in VALID_RECORD_TYPES else "UNKNOWN"
    async with AsyncSessionLocal() as s:
        rec = await s.get(IncomingRecord, run.record_id, with_for_update=True)
        ctx = handlers.Ctx(session=s, record=rec, trace_id=run.trace_id, overrides=run.overrides)
        try:
            result: handlers.PersistResult = await handler(ctx, instance)
        except handlers.DependencyMissing as exc:
            await s.rollback()
            queued = bool(exc.key) and await records_repo.pending_internal_with(
                s, exc.key, exc.value, exc.parent_type, exclude=run.record_id)
            await _wait_or_fail(run, record_type, exc, queued)
            return
        except handlers.DataError as exc:
            await s.rollback()
            await run.finish("FAILED", f"Data error: {exc}", record_type=record_type,
                             audits=[{"action": "PERSIST_FAILED", "details": {"error": str(exc)}}])
            return

        for spec in extra_signals + result.signals:
            signals_repo.add(s, rec.record_id, spec, run.trace_id)
        rec.record_type = record_type
        rec.processing_status = result.status
        rec.processing_remarks = result.remarks[:4000]
        rec.review_reason = result.review_reason
        rec.review_details = result.review_details
        rec.processed_at = _now()
        rec.next_attempt_at = None
        audit.add(s, record_id=rec.record_id, trace_id=run.trace_id, invoice_id=result.invoice_id,
                  action="HELD_FOR_REVIEW" if result.status == "REVIEW_REQUIRED" else "PERSISTED",
                  details={"document_type": doc_type, "remarks": result.remarks, "entity": result.entity,
                           "review_reason": result.review_reason, "signals": [x.code for x in result.signals]})
        audit.add(s, record_id=rec.record_id, trace_id=run.trace_id, action="PROCESSING_FINISHED",
                  details={"status": result.status, "remarks": result.remarks})
        await signals_repo.refresh_risk_level(s, rec.record_id)
        requeued = await _requeue_invoices(s, doc_type, result)
        await s.commit()
    if result.invoice_id or requeued:
        from app.invoicing.worker import invoice_worker
        invoice_worker.notify()


async def _requeue_invoices(s, doc_type: str, result: "handlers.PersistResult") -> int:
    """A new PO, goods receipt or email can settle an invoice that is on hold: match it again."""
    from app.invoicing.runner import requeue_waiting
    from sqlalchemy import select

    from app.models import EmailReference, GoodsReceipt
    entity = result.entity or {}
    if doc_type == "GR" and entity.get("gr_id"):
        gr = await s.get(GoodsReceipt, UUID(entity["gr_id"]))
        return await requeue_waiting(s, po_ids=[gr.po_id]) if gr else 0
    if doc_type == "PO" and entity.get("po_id"):
        from app.invoicing.cases import link_arrived_po
        linked = await link_arrived_po(s, UUID(entity["po_id"]))
        return linked + await requeue_waiting(s, po_ids=[UUID(entity["po_id"])])
    if doc_type == "EMAIL" and entity.get("email_id"):
        refs = (await s.execute(select(EmailReference).where(EmailReference.email_id == UUID(entity["email_id"])))).scalars().all()
        return await requeue_waiting(s, po_ids=[r.po_id for r in refs if r.po_id],
                                     invoice_ids=[r.invoice_id for r in refs if r.invoice_id])
    return 0


# Which ERP template creates each kind of parent (named in the failure message).
PARENT_TEMPLATE = {"SUPPLIER": "New supplier", "ITEM": "New item", "USER": "New user",
                   "CONTRACT": "New contract", "PO": "Purchase order"}


async def _wait_or_fail(run: Run, record_type: str, exc: "handlers.DependencyMissing", queued: bool) -> None:
    """Wait only while the missing parent is queued (same upload or an earlier one); otherwise fail now.

    Seeding is meant to be simple and quick to diagnose: a reference to something that was never sent
    fails in seconds with a message that says what to send first, instead of retrying for minutes.
    """
    missing = str(exc)
    if queued and run.attempt < settings.max_dependency_attempts:
        delay = settings.dependency_backoff_seconds[min(run.attempt - 1, len(settings.dependency_backoff_seconds) - 1)]
        await run.step(
            audits=[{"action": "DEPENDENCY_WAIT", "details": {"missing": missing, "attempt": run.attempt,
                                                              "retry_in_seconds": delay}}],
            processing_status="PENDING", record_type=record_type, next_attempt_at=_now() + timedelta(seconds=delay),
            processing_remarks=f"Waiting for {missing}, which is still queued "
                               f"(attempt {run.attempt} of {settings.max_dependency_attempts})")
        return
    if queued:
        remark = f"Missing {missing}: it was still queued after {run.attempt} attempts"
    else:
        hint = PARENT_TEMPLATE.get(exc.parent_type or "")
        remark = (f"Missing {missing}: it is not in the ERP data and is not queued. Send it first"
                  + (f" (template: {hint})." if hint else "."))
    await run.finish("FAILED", remark, record_type=record_type,
                     audits=[{"action": "DEPENDENCY_MISSING", "details": {
                         "missing": missing, "parent_type": exc.parent_type, "key": exc.key, "value": exc.value,
                         "was_queued": queued, "attempt": run.attempt}}])


__all__ = ["process_record", "INTERNAL_TYPES"]
