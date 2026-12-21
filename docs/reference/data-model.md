# Data model

PostgreSQL 16. The baseline is [`db/init.sql`](../../db/init.sql), and changes are in [`db/migrations/`](../../db/migrations), applied once each on API startup and tracked in `schema_migrations`. Keys are UUIDs. Money is `NUMERIC(18,2)`, quantities `NUMERIC(18,6)`.

```mermaid
erDiagram
    incoming_records ||--o{ audit_logs : "every step"
    incoming_records ||--o{ risk_signals : raises
    incoming_records ||--o| invoices : source
    incoming_records ||--o| emails : source

    suppliers ||--o{ supplier_contacts : has
    suppliers ||--o{ contracts : signs
    suppliers ||--o{ purchase_orders : receives
    contracts ||--o{ contract_lines : has
    contracts ||--o{ contract_amendments : "changes price"
    items ||--o{ uom_conversions : has
    purchase_orders ||--o{ purchase_order_lines : has
    purchase_orders ||--o{ goods_receipts : "received by"
    goods_receipts ||--o{ goods_receipt_lines : has

    invoices ||--o{ invoice_lines : has
    invoices }o--o| purchase_orders : "bills"
    invoices }o--o| suppliers : "from"
    invoices ||--o{ invoice_exceptions : "failed checks"
    invoices ||--o{ agent_decisions : proposals
    agent_decisions ||--o{ approvals : "decided by a person"
    approvals ||--o{ invoice_receipt_allocations : commits
    invoice_lines ||--o{ invoice_receipt_allocations : ""
    goods_receipt_lines ||--o{ invoice_receipt_allocations : ""
    invoices ||--o{ invoice_actions : "reviewer actions"
    emails ||--o{ email_references : "mentions"
    email_references }o--o| invoices : ""
    email_references }o--o| purchase_orders : ""
```

## Intake and audit

**`incoming_records`**: one row per document received, on either channel. This is the work queue and the root of the audit trail.

| Column | Notes |
|---|---|
| `record_id`, `batch_id`, `source_filename`, `source_channel` (`INTERNAL`/`EXTERNAL`) | |
| `raw_payload` JSONB | Exactly what arrived, kept as evidence |
| `content_hash` UNIQUE | SHA-256 over channel + canonical JSON: exact resends are not stored twice |
| `record_type` | `INVOICE`, `EMAIL`, `PO`, `GR`, `CONTRACT`, …, `UNKNOWN` |
| `guardrail_status` | `PENDING`, `PASSED`, `FAILED` |
| `processing_status` | See [record statuses](pipelines.md#record-statuses-incoming_recordsprocessing_status) |
| `review_reason`, `review_details` | Why a person is needed |
| `guardrail_details`, `classification_details` JSONB | Layer A findings, model verdicts, schema attempts |
| `risk_level` | `NONE`/`LOW`/`MEDIUM`/`HIGH` (highest open signal) |
| `priority`, `attempt_count`, `next_attempt_at` | Queue ordering and retries |
| `trace_id` | Shared by every audit row of this document |

**`audit_logs`**: append-only, one row per step.

| Column | Notes |
|---|---|
| `record_id`, `invoice_id`, `decision_id`, `approval_id` | Whatever the step touched |
| `actor_type` (`SYSTEM`, `AI_AGENT`, `HUMAN`), `actor_id` | Model name for AI rows; the reviewer's name for human rows |
| `action`, `details` JSONB | For LLM rows: model, prompt id and version, tokens, cost, latency |
| `before_value`, `after_value` | For human changes |
| `idempotency_key` UNIQUE | A retried step doesn't write twice |
| `retain_until` | `NOW() + 7 years` |

**`risk_signals`**: advisory flags.

* `signal_code`: `BANK_DETAILS_CHANGE_REQUEST`, `BANK_MISMATCH_VS_MASTER`, `UNVERIFIED_SENDER`, `SENDER_DOMAIN_MISMATCH`, `URGENCY_PRESSURE`, `POSSIBLE_DUPLICATE_INVOICE`, `PROMPT_INJECTION_ATTEMPT`, `NEW_SUPPLIER_DETAILS`, `MASTER_DATA_CHANGE_REQUEST`
* `severity`, `source` (`RULE`/`LLM`), `evidence`, `status` (`OPEN`/`ACKNOWLEDGED`/`DISMISSED`), reviewer and note

## Master data (ERP channel only)

| Table | Key columns |
|---|---|
| `users` | `email`, `name`, `role`, `is_active` |
| `suppliers` | `supplier_code`, `supplier_name`, `tax_id`, `bank_account`, `ifsc_code`, `beneficiary_name`, `payment_terms_days`, `status`, `version` |
| `supplier_contacts` | `supplier_id`, `contact_name`, `email`, `phone`, `is_verified` (the callback contact for bank changes), `is_active` |
| `items` | `sku`, `item_name`, `description`, `base_uom` |
| `uom_conversions` | `item_id`, `from_uom`, `to_uom`, `conversion_factor` |
| `matching_rules` | `rule_code`, `rule_parameters` JSONB, `effective_from`, `is_active`, `version` |

## Commercial documents (ERP channel only)

| Table | Key columns |
|---|---|
| `contracts` / `contract_lines` | Supplier, validity dates, currency, terms; per line `sku`, `agreed_unit_price`, `uom`, MOQ |
| `contract_amendments` | `contract_line`, `revised_unit_price`, `effective_from`/`to`, `reason`, `approved_by`, `status` (`PENDING`/`APPROVED`/`REJECTED`). Only an APPROVED amendment in effect on the invoice date changes the agreed price. |
| `purchase_orders` / `purchase_order_lines` | `po_number`, supplier, `buyer_email`, dates, `freight_amount`, `status` (`OPEN` → `PARTIALLY_RECEIVED` → `FULLY_RECEIVED`, `CLOSED`, `CANCELLED`), `version`; lines with `sku`, `quantity`, `uom`, `unit_price`, `tax_rate`, contract link |
| `goods_receipts` / `goods_receipt_lines` | `gr_number`, PO, `receipt_date`, `status` (only `POSTED` counts); per line received, rejected and returned quantities |

## Invoices and decisions

**`invoices`**

| Column group | Columns |
|---|---|
| As reported by the supplier | `invoice_number`, `reported_supplier_code`, `reported_supplier_name`, `reported_tax_id`, `reported_bank_account`, `reported_ifsc_code`, `reported_contact_email`, `reported_po_number`, amounts, dates, terms |
| Resolved by Orvane | `supplier_id`, `po_id`, `original_invoice_id` (corrected invoices), `invoice_number_normalized` |
| Lifecycle | `status` ([invoice states](matching-and-approval.md#human-approval)), `processing_status` (`PENDING` → `MATCHING` → `AGENT_RUNNING` → `DONE`, or `WAITING`, `FAILED`), `match_status`, `match_result` JSONB (every check), `approved_amount`, `hold_reason`, `routed_to`, `agent_note`, `trace_id` |

| Table | Purpose |
|---|---|
| `invoice_lines` | As billed, with `po_line_id` when resolved, `reported_sku`, `reported_description` |
| `invoice_exceptions` | One row per failed check: `check_code`, `expected_value`, `actual_value`, `variance_amount`, `status` |
| `agent_decisions` | One proposal per match run: `decided_by` (`CODE`/`AGENT`), `review_label` (`THREE_WAY_MATCH`/`RECOMMENDED`/`NEEDS_PERSON`), `recommended_action`, `amount_basis`, `proposed_payable_amount`, `reasoning`, `evidence_snapshot`, `validation`, `payload_hash`, `match_fingerprint`, model, prompt version, tokens, cost, latency, tool calls, `status` |
| `approvals` | `decision_id`, `approver_name`, `decision` (`APPROVED`/`REJECTED`), `approved_payload_hash`, comments |
| `invoice_receipt_allocations` | Received quantity committed to an approved invoice line, so it can't be billed twice |
| `invoice_actions` | Every reviewer action (`APPROVE`, `REJECT`, `SEND_EMAIL`, `ROUTE`, `HOLD`, `ASK_AGENT_AGAIN`, `LINK_PO`, `REOPEN`) with actor, note and details; kept 7 years |
| `emails` | Inbound (from intake) and outbound (composed on a case): sender, recipient, subject, body, `sender_verified`, `direction`, `invoice_id` |
| `email_references` | Email ↔ exactly one of invoice / PO / GR, with `relevance_score`, `matching_reason`, `confirmation_status` |

## Evaluation tables

`test_cases`, `test_runs` and `test_results` are reserved for recording eval runs: model, prompt version, code version, ruleset version, pass/fail, safety violations, latency and cost. The dataset itself lives in git ([evaluation dataset](prompts-eval-tests.md#evaluation-dataset)).

---

[← Documentation index](../README.md) · [Project README](../../README.md)
