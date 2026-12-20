"""The exception agent's tool loop (LangChain + Claude).

The model gets the case (facts and failed checks computed by code), may call the
read-only tools, and must finish by calling submit_recommendation. Limits: a tool-call
budget, a turn budget and an overall timeout. Never raises: any failure comes back as
AgentRun.error and the case goes to a person.
"""

import asyncio
import json
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from pydantic import ValidationError

from app.agent.policy import allowed_actions
from app.agent.schemas import Recommendation
from app.agent.tools import TOOLS, run_tool
from app.config import settings
from app.llm.client import cost_usd
from app.llm.prompts import load_prompt
from app.matching.checks import MatchResult, _plain, mask
from app.matching.facts import Snapshot

SUBMIT = "submit_recommendation"


def _inline_refs(schema: dict) -> dict:
    """Pydantic puts nested models under $defs; inline them so the tool schema is self-contained."""
    defs = schema.pop("$defs", {})

    def walk(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(dict(defs[node["$ref"].split("/")[-1]]))
            return {k: walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    return walk(schema)


def tool_definitions() -> list[dict]:
    defs = [{"name": t.name, "description": t.description, "input_schema": _inline_refs(t.args.model_json_schema())}
            for t in TOOLS.values()]
    defs.append({"name": SUBMIT, "description": Recommendation.__doc__.strip(),
                 "input_schema": _inline_refs(Recommendation.model_json_schema())})
    return defs


def build_case(snap: Snapshot, result: MatchResult, reviewer_note: str | None = None) -> dict:
    inv = snap.invoice
    return _plain({
        "invoice": {
            "invoice_id": inv.invoice_id, "invoice_number": inv.invoice_number, "invoice_date": inv.invoice_date,
            "supplier_code": snap.supplier.supplier_code if snap.supplier else inv.reported_supplier_code,
            "supplier_name_on_invoice": inv.reported_supplier_name,
            "bank_account_on_invoice": mask(inv.reported_bank_account),
            "po_number": snap.po.po_number if snap.po else inv.reported_po_number,
            "currency": inv.currency, "subtotal": inv.subtotal, "freight_amount": inv.freight_amount,
            "tax_amount": inv.tax_amount, "total_amount": inv.total_amount,
            "payment_terms_days": inv.payment_terms_days,
            "corrects_invoice": snap.original.invoice_number if snap.original else None,
            "lines": [{"invoice_line_id": l.invoice_line_id, "line_number": l.line_number, "sku": l.sku,
                       "description (untrusted text)": l.description, "quantity": l.quantity, "uom": l.uom,
                       "unit_price": l.unit_price, "tax_rate": l.tax_rate, "line_amount": l.line_amount}
                      for l in inv.lines],
        },
        "purchase_order": {"po_id": snap.po.po_id, "po_number": snap.po.po_number, "buyer_email": snap.po.buyer_email,
                           "status": snap.po.status, "freight_amount": snap.po.freight_amount} if snap.po else None,
        "failed_checks": [{"check_code": c.code, "line_number": c.line_number, "message": c.message,
                           "expected": c.expected, "actual": c.actual} for c in result.exceptions],
        "warnings": [{"check_code": c.code, "line_number": c.line_number, "message": c.message}
                     for c in result.checks if not c.passed and c.severity != "BLOCK"],
        "passed_checks": sorted({c.code for c in result.checks if c.passed}),
        "line_quantities_in_base_unit": [{"line_number": l.line_number, "po_line_number": l.po_line_number,
                                          "invoiced": l.qty_base, "received_and_unbilled": l.available_base,
                                          "base_uom": l.base_uom, "goods_receipts": l.gr_numbers}
                                         for l in result.lines],
        "price_tolerance": result.price,
        "freight": result.freight,
        "payable_options_computed_by_code": result.payable,
        "maximum_payable_without_extra_freight": result.max_payable,
        "actions_code_will_accept": allowed_actions(result),
        "reviewer_note (from a person, trusted)": reviewer_note,
    })


@dataclass
class AgentRun:
    model: str
    prompt_id: str
    prompt_version: str
    recommendation: Recommendation | None = None
    error: str | None = None
    tool_log: list[dict] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: Decimal = Decimal(0)
    latency_ms: int = 0
    turns: int = 0

    @property
    def tool_calls(self) -> int:
        return len(self.tool_log)

    def audit_details(self) -> dict:
        return {"model": self.model, "prompt_id": self.prompt_id, "prompt_version": self.prompt_version,
                "error": self.error, "turns": self.turns, "tool_calls": self.tool_calls,
                "input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "cost_usd": str(self.cost_usd), "latency_ms": self.latency_ms}


def default_model() -> Any:
    from langchain_anthropic import ChatAnthropic

    return ChatAnthropic(
        model=settings.agent_model, api_key=settings.anthropic_api_key, max_tokens=settings.llm_max_tokens,
        output_config={"effort": settings.agent_effort}, timeout=settings.llm_timeout_seconds, max_retries=2,
    ).bind_tools(tool_definitions())


async def investigate(snap: Snapshot, result: MatchResult, *, reviewer_note: str | None = None,
                      model: Any = None, trace_id: str | None = None) -> AgentRun:
    prompt = load_prompt("agent")
    run = AgentRun(model=settings.agent_model, prompt_id=prompt.id, prompt_version=prompt.version)
    if model is None:
        if not settings.anthropic_api_key:
            run.error = "ANTHROPIC_API_KEY is not configured"
            return run
        model = default_model()
    case = json.dumps(build_case(snap, result, reviewer_note), indent=1, ensure_ascii=False)
    messages: list[BaseMessage] = list(prompt.template.format_messages(case=case))
    started = time.perf_counter()
    try:
        await asyncio.wait_for(_loop(run, model, messages, trace_id, str(snap.invoice.invoice_id)),
                               timeout=settings.agent_timeout_seconds)
    except asyncio.TimeoutError:
        run.error = f"Timed out after {settings.agent_timeout_seconds:.0f}s"
    except Exception as exc:  # noqa: BLE001 - API errors, refusals, bad output
        run.error = f"{type(exc).__name__}: {str(exc)[:500]}"
    run.latency_ms = int((time.perf_counter() - started) * 1000)
    run.cost_usd = cost_usd(run.model, run.input_tokens, run.output_tokens)
    return run


async def _loop(run: AgentRun, model: Any, messages: list[BaseMessage], trace_id: str | None, invoice_id: str) -> None:
    nudges = 0
    config = {"run_name": f"exception_agent:{run.prompt_version}", "tags": ["exception-agent"],
              "metadata": {"trace_id": trace_id, "invoice_id": invoice_id, "model": run.model}}
    for _ in range(settings.agent_max_turns):
        run.turns += 1
        ai: AIMessage = await model.ainvoke(messages, config=config)
        usage = getattr(ai, "usage_metadata", None) or {}
        run.input_tokens += int(usage.get("input_tokens", 0) or 0)
        run.output_tokens += int(usage.get("output_tokens", 0) or 0)
        if (getattr(ai, "response_metadata", None) or {}).get("stop_reason") == "refusal":
            raise RuntimeError("Model refused the request")
        messages.append(ai)
        calls = list(ai.tool_calls or [])
        if not calls:
            nudges += 1
            if nudges > 2:
                raise RuntimeError("The agent did not submit a recommendation")
            messages.append(HumanMessage(f"Call {SUBMIT} now with your recommendation."))
            continue

        for tc in calls:
            name, args, call_id = tc["name"], tc.get("args") or {}, tc["id"]
            if name == SUBMIT:
                try:
                    run.recommendation = Recommendation.model_validate(args)
                except ValidationError as exc:
                    details = [{"loc": e["loc"], "msg": e["msg"]} for e in exc.errors(include_url=False)]
                    messages.append(ToolMessage(json.dumps({"error": "Invalid recommendation", "details": _plain(details)}),
                                                tool_call_id=call_id))
                    continue
                messages.append(ToolMessage(json.dumps({"ok": True}), tool_call_id=call_id))
                continue
            if run.tool_calls >= settings.agent_max_tool_calls:
                out = {"error": f"Tool budget of {settings.agent_max_tool_calls} calls used. Submit your recommendation now."}
            else:
                out = await run_tool(name, args)
                run.tool_log.append({"tool": name, "args": _plain(args), "ok": "error" not in out,
                                     "result_chars": len(json.dumps(out, default=str))})
            messages.append(ToolMessage(json.dumps(out, default=str, ensure_ascii=False)[:20000], tool_call_id=call_id))
        if run.recommendation is not None:
            return
    raise RuntimeError(f"No recommendation after {settings.agent_max_turns} turns")
