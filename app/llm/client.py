"""LangChain ChatAnthropic wrapper for structured LLM stages.

* Uses with_structured_output(method="json_schema"): current Claude models reject the
  forced tool_choice that the default "function_calling" method relies on.
* Never raises: every failure (no key, timeout, refusal, invalid output) comes back as
  LLMCall.error, and callers treat an error as "not safe to PASS".
* Records model, prompt id/version, latency, tokens and cost for the audit log.
"""

import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from langchain_anthropic import ChatAnthropic
from pydantic import BaseModel

from app.config import settings
from app.llm.prompts import Prompt


@dataclass
class LLMCall:
    stage: str
    model: str
    effort: str
    prompt_id: str
    prompt_version: str
    parsed: Any = None
    error: str | None = None
    latency_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: Decimal = Decimal("0")
    stop_reason: str | None = None
    served_model: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.error is None and self.parsed is not None

    def audit_details(self) -> dict:
        details = {
            "stage": self.stage, "model": self.model, "served_model": self.served_model,
            "effort": self.effort, "prompt_id": self.prompt_id, "prompt_version": self.prompt_version,
            "latency_ms": self.latency_ms, "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens, "cost_usd": str(self.cost_usd),
            "stop_reason": self.stop_reason, "error": self.error,
        }
        if isinstance(self.parsed, BaseModel):
            details["output"] = self.parsed.model_dump(mode="json")
        return details


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> Decimal:
    price_in, price_out = settings.model_prices.get(model, (Decimal("0"), Decimal("0")))
    return ((price_in * input_tokens) + (price_out * output_tokens)) / Decimal(1_000_000)


def _model(name: str, effort: str) -> ChatAnthropic:
    return ChatAnthropic(
        model=name,
        api_key=settings.anthropic_api_key,
        max_tokens=settings.llm_max_tokens,
        # Thinking stays at the model default (adaptive); effort controls depth and cost.
        output_config={"effort": effort},
        timeout=settings.llm_timeout_seconds,
        max_retries=2,
    )


async def invoke_structured(
    *, stage: str, model: str, effort: str, prompt: Prompt, schema: type[BaseModel],
    variables: dict[str, Any], trace_id: str | None = None, record_id: str | None = None,
) -> LLMCall:
    call = LLMCall(stage=stage, model=model, effort=effort, prompt_id=prompt.id, prompt_version=prompt.version)
    if not settings.anthropic_api_key:
        call.error = "ANTHROPIC_API_KEY is not configured"
        return call

    chain = prompt.template | _model(model, effort).with_structured_output(
        schema, method="json_schema", include_raw=True
    )
    started = time.perf_counter()
    try:
        out = await chain.ainvoke(
            variables,
            config={
                "run_name": f"{stage}:{prompt.id}@{prompt.version}",
                "tags": ["ingestion", stage],
                "metadata": {"trace_id": trace_id, "record_id": record_id, "model": model},
            },
        )
    except Exception as exc:  # timeouts, API errors, refusals
        call.latency_ms = int((time.perf_counter() - started) * 1000)
        call.error = f"{type(exc).__name__}: {str(exc)[:500]}"
        return call
    call.latency_ms = int((time.perf_counter() - started) * 1000)

    raw = out.get("raw")
    if raw is not None:
        usage = getattr(raw, "usage_metadata", None) or {}
        call.input_tokens = int(usage.get("input_tokens", 0) or 0)
        call.output_tokens = int(usage.get("output_tokens", 0) or 0)
        meta = getattr(raw, "response_metadata", {}) or {}
        call.stop_reason = meta.get("stop_reason")
        call.served_model = meta.get("model_name") or meta.get("model")
    call.cost_usd = cost_usd(model, call.input_tokens, call.output_tokens)

    if out.get("parsing_error") is not None:
        err = out["parsing_error"]
        call.error = f"{type(err).__name__}: {str(err)[:500]}"
    elif call.stop_reason == "refusal":
        call.error = "Model refused the request"
    else:
        call.parsed = out.get("parsed")
        if call.parsed is None:
            call.error = "No structured output returned"
    return call
