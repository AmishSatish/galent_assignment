from decimal import Decimal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str
    anthropic_api_key: str = ""
    environment: str = "development"

    # --- LLM stages -------------------------------------------------------
    guardrail_stage1_model: str = "claude-haiku-5-5"
    guardrail_stage1_effort: str = "low"
    guardrail_stage2_model: str = "claude-opus-5-5"
    guardrail_stage2_effort: str = "medium"
    guardrail_confidence_threshold: float = 0.85
    classification_model: str = "claude-haiku-5-5"
    classification_effort: str = "low"
    extraction_model: str = "claude-haiku-5-5"
    extraction_effort: str = "low"
    llm_max_tokens: int = 8000
    llm_timeout_seconds: float = 90.0

    # USD per million tokens (input, output). Used for per-record cost in the audit log.
    model_prices: dict[str, tuple[Decimal, Decimal]] = {
        "claude-haiku-5-5": (Decimal("0.10"), Decimal("0.50")),
        "claude-opus-5-5": (Decimal("4.00"), Decimal("20.00")),
        "claude-sonnet-5-5": (Decimal("2.00"), Decimal("10.00")),
    }

    # --- Worker -------------------------------------------------------------
    worker_concurrency: int = 4
    worker_poll_seconds: float = 1.0
    # A record waits for a missing parent only while that parent is queued; otherwise it fails at once.
    max_dependency_attempts: int = 10
    # Waits between those retries (seconds); about 4 minutes in total.
    dependency_backoff_seconds: list[int] = [2, 5, 10, 20, 30, 30, 30, 60, 60]

    # --- Invoice matching and the exception agent (Phase 2) ------------------
    # Off by default so no API credit is spent until you turn it on. When off, invoices with
    # exceptions still go to the Review queue, marked "needs a person".
    agent_enabled: bool = False
    agent_model: str = "claude-opus-5-5"
    agent_effort: str = "medium"
    agent_max_tool_calls: int = 10
    agent_max_turns: int = 14
    agent_timeout_seconds: float = 240.0
    # Below this confidence the recommendation is shown as "needs a person".
    agent_min_confidence: float = 0.7
    invoice_worker_concurrency: int = 2

    # --- Intake limits --------------------------------------------------------
    max_files_per_request: int = 200
    max_request_bytes: int = 10 * 1024 * 1024
    max_document_bytes: int = 1 * 1024 * 1024
    max_nesting_depth: int = 50
    max_total_keys: int = 5000
    max_array_length: int = 1000
    max_string_length: int = 100_000

    # Audit records are kept for seven years.
    audit_retention_years: int = 7

    # Orvane's own mail domain: senders here are internal staff, not suppliers.
    internal_email_domain: str = "orvane.example"


settings = Settings()
