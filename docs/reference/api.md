# API reference

Every screen is built on this JSON API. Interactive docs with request schemas are at **http://localhost:8000/docs** (Swagger UI), with the raw spec at `/openapi.json`.

* **Base path:** `/api/v1` (except `/health` and the page routes)
* **Auth:** none in this demo. The API binds to `127.0.0.1` only (see [known limits](architecture.md#security-and-known-limits)).
* **Format:** JSON in and out. IDs are UUIDs. Timestamps are ISO 8601 with a timezone. Money is a decimal string or number in INR.
* **Errors:** `{"detail": "..."}` with:
  * `400`: empty request
  * `404`: unknown id
  * `409`: the action isn't allowed in the current state, or a stale proposal
  * `413`: too large or too many files
  * `422`: the request body failed validation

**Human actions.** Every endpoint that records a person's decision takes at least:

```json
{ "reviewer": "Divya Menon", "note": "Checked the GRN with the warehouse" }
```

`reviewer` is 1–100 characters, and `note` is 3–2000 characters and required. Both are written to the audit log. The reviewer name is typed, not verified.

---

## System and pages

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness: `{"status": "ok"}` |
| GET | `/` | Redirects to `/activity` |
| GET | `/activity`, `/review`, `/erp`, `/intake` | HTML screens (see [screens](screens.md)) |
| GET | `/docs`, `/openapi.json` | Swagger UI and the OpenAPI spec |

---

## Intake

The URL sets the channel. Nothing in the JSON can change it. All four endpoints return **202 Accepted** at once, and processing continues in the background.

| Method | Path | Channel | Body |
|---|---|---|---|
| POST | `/api/v1/internal/intake/files` | ERP (strict) | `multipart/form-data`, one or more `files` |
| POST | `/api/v1/internal/intake/json` | ERP (strict) | Raw JSON body; optional `X-Filename` header |
| POST | `/api/v1/intake/files` | External | `multipart/form-data`, one or more `files` |
| POST | `/api/v1/intake/json` | External | Raw JSON body; optional `X-Filename` header |

**Limits:** `MAX_FILES_PER_REQUEST` (200) and `MAX_REQUEST_BYTES` (10 MiB) give `413`. Per-document limits (size, nesting, keys, array and string length) are checked by the pipeline and reject that document only.

A file or body may hold one document, a list of documents, or `{"documents": [...]}`. Formats: [document-formats.md](document-formats.md).

**Response:**

```json
{
  "batch_id": "6f1c…",
  "channel": "EXTERNAL",
  "files": [
    { "filename": "C01__invoice.json", "error": null,
      "documents": [ { "index": 0, "record_id": "a1b2…", "status": "ACCEPTED" } ] },
    { "filename": "again.json", "error": null,
      "documents": [ { "index": 0, "record_id": "a1b2…", "status": "DUPLICATE", "duplicate_of": "a1b2…" } ] },
    { "filename": "G13__invoice_truncated.json", "error": "Invalid JSON: …",
      "documents": [ { "index": 0, "record_id": "c3d4…", "status": "REJECTED", "duplicate_of": null } ] }
  ],
  "totals": { "files": 3, "accepted": 1, "duplicates": 1, "rejected": 1 }
}
```

* `ACCEPTED`: a new `incoming_records` row, queued.
* `DUPLICATE`: the exact document (by content hash on this channel) was already received. No new row is created, and the copy is logged against the original.
* `REJECTED`: the file isn't valid JSON. The text is still stored for audit.

```bash
curl -s -F "files=@eval/datasets/orvane25/erp/01_users.json" localhost:8000/api/v1/internal/intake/files
curl -s -H "Content-Type: application/json" -H "X-Filename: note.json" \
     --data @eval/datasets/orvane25/external/1_before_invoices/C04__buyer_freight_approval.json \
     localhost:8000/api/v1/intake/json
```

### Uploads

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/intake/batches?channel=INTERNAL\|EXTERNAL&limit=20` | Recent uploads on a channel: files, document counts, outcomes |
| GET | `/api/v1/intake/batches/{batch_id}` | One upload: `total`, `finished`, every record with its `last_action`, and the `copies` (duplicates) it produced |

### Templates

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/templates?channel=INTERNAL\|EXTERNAL` | The intake templates. Each has `id`, `title`, `description`, `documents`, `creates`, `needs` (what must already exist), `caveats`, and for ERP a `tier`. They are read from `app/web/doc_templates/` on every request. |

---

## Records (documents)

One record is one document received on either channel.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/records` | List records |
| GET | `/api/v1/records/{record_id}` | Full detail, as shown in the record drawer |

**List filters (`GET /records`):**
* `status`: processing status
* `type`: record type
* `channel`: `INTERNAL`/`EXTERNAL`
* `risk`: risk level
* `review_reason`
* `date_from`, `date_to`
* `updated_since`: for live polling
* `cursor`, `limit` (≤ 200)

The list returns `{items, next_cursor, total, server_time}`. Each item is a record summary:

* `record_id`, `batch_id`, `source_filename`, `source_channel`, `record_type`
* `guardrail_status`, `processing_status`, `processing_remarks`, `review_reason`
* `risk_level`, `signal_codes`, `decided_by`, `classification_method`
* `attempt_count`, `ingested_at`, `processed_at`, …

**Detail (`GET /records/{id}`)** adds:

* `raw_payload`, `content_hash`
* `guardrail_details`: Layer A findings, both model verdicts, the decision
* `classification_details`, `review_details`
* `signals`: risk signals raised by this record
* `audit_trail`: every audit row, in order. `?audit_since=` returns only newer rows.
* `pipeline`: the checkpoint map shown on screen
* `invoice_case`: for an invoice, its status, match status, failed-check count and latest proposal

### Actions on records

All take the human-action body, return the updated record summary, and give `409` if the record is not in a state that allows the action.

| Method | Path | Extra body | Allowed when | Effect |
|---|---|---|---|---|
| POST | `/api/v1/records/{id}/guardrail-review` | `decision`: `RELEASE` \| `REJECT` | `REVIEW_REQUIRED` / `GUARDRAIL_UNCERTAIN` | Release: guardrail passed, back to `PENDING`, and the pipeline continues. Reject: `REJECTED`. |
| POST | `/api/v1/records/{id}/duplicate-review` | `decision`: `NOT_DUPLICATE` \| `CONFIRM_DUPLICATE` | `REVIEW_REQUIRED` / `POSSIBLE_DUPLICATE` | Not a duplicate: stored and processed. Confirm: `REJECTED`. |
| POST | `/api/v1/records/{id}/reprocess` | | `FAILED`, `REVIEW_REQUIRED` or `REJECTED`, except master-data holds and unparseable input | Back to `PENDING`. The whole pipeline runs again, including model calls. |
| POST | `/api/v1/records/{id}/dismiss` | | `FAILED` | Taken off the Problems list. It stays `FAILED` and audited. |

### Re-running AI failures

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/v1/overview/reprocess-ai-failures` | Reprocess every record held because a model call failed (no key, no credit, API error). This spends API credit. Returns `{requeued, skipped[]}`, or `409` if there are none. |

---

## Review queue

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/review-queue` | Everything waiting for a person, grouped: `guardrail` (with `ai_unavailable` per item), `duplicates`, `master_data`, `extraction`, `failed`, `alerts` (open risk signals not attached to an invoice) |
| GET | `/api/v1/review-queue/processed` | Documents a person settled in the last 30 days, with the last action, who did it and whether it can be reprocessed |

---

## Risk signals

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/risk-signals?code=&severity=&status=&limit=&offset=` | List signals: `{items, total}` |
| POST | `/api/v1/risk-signals/{signal_id}/review` | Settle a signal. Body: the human action plus `action`: `ACKNOWLEDGE` (checked, still safe) or `DISMISS` (not a concern). If the signal belongs to an open invoice, the invoice is **matched again** (`invoice_rematched: true`), since an open MEDIUM or HIGH signal blocks approval. |

---

## Invoice cases

An invoice case is a stored invoice plus its match result, proposals, emails and reviewer actions. Only `/approve` can change money, and only for the exact proposal the reviewer saw.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/invoice-cases` | Open cases, plus `counts` (`by_status`, `awaiting_decision`) |
| GET | `/api/v1/invoice-cases?view=processed` | Settled cases (approved, rejected, superseded) |
| GET | `/api/v1/invoice-cases/{invoice_id}` | Full case: see below |

**Case detail fields:**

| Field | Content |
|---|---|
| `invoice`, `lines` | The invoice as stored, with resolved `supplier_name`, `supplier_code`, `po_number`, `buyer_email` |
| `match` | Every check (`code`, `group`, `passed`, `severity`, `message`, `expected`, `actual`), the per-line base-unit figures, `payable` amounts per basis, `price` tolerance, `freight`, and `po_candidates` when the PO is missing |
| `exceptions` | Open failed checks |
| `decision` | The current proposal: `action`, `label` (`THREE_WAY_MATCH`, `RECOMMENDED`, `NEEDS_PERSON`), `amount`, `amount_basis`, `approvable`, `reasoning`, `proposed_changes`, `validation`, `recommendation`, `tool_log`, `draft_email`, **`payload_hash`**, and model, tokens, cost and latency |
| `last_decision`, `decisions` | The latest proposal, and all proposals in brief |
| `signals` | Risk signals on this invoice |
| `emails` | Inbound (linked to the invoice or its PO) and outbound |
| `recipients` | The contacts on file for `SUPPLIER`, `BUYER` and `SUPPLIER_MASTER` |
| `actions`, `approvals`, `allocations` | Reviewer history, approvals, and the received quantity committed |
| `pipeline`, `record_id`, `trace_id`, `agent_enabled` | |

### Actions on invoice cases

Every action takes the human-action body and returns the updated case detail. A `409` means the action isn't allowed now; the `detail` message says why.

| Method | Path | Extra body | Effect |
|---|---|---|---|
| POST | `/api/v1/invoice-cases/{id}/approve` | `decision_id`, `payload_hash` (64 hex) | Applies the proposal's action (pay, hold, credit note, route, reject duplicate). `409` if the proposal can't be approved as it stands, if `payload_hash` is not the current proposal's, or if the facts changed since it was made. In that last case the proposal is superseded and the invoice is re-matched. See [approval](matching-and-approval.md#human-approval). |
| POST | `/api/v1/invoice-cases/{id}/reject` | `decision_id` | Invoice `REJECTED`. Final unless reopened. |
| POST | `/api/v1/invoice-cases/{id}/reopen` | | Only from `REJECTED`. Back to `AWAITING_APPROVAL` and re-matched. |
| POST | `/api/v1/invoice-cases/{id}/hold` | | `ON_HOLD`. Matched again when a related document arrives. |
| POST | `/api/v1/invoice-cases/{id}/route` | `to`: `BUYER` \| `SUPPLIER_MASTER` | `ON_HOLD` with `routed_to` |
| POST | `/api/v1/invoice-cases/{id}/email` | `to`: `SUPPLIER` \| `BUYER` \| `SUPPLIER_MASTER`, `subject`, `body` | Stores an outbound email to the contact on file for that role. Nothing is sent in this demo. |
| POST | `/api/v1/invoice-cases/{id}/link-po` | `po_number` | Attaches the PO and re-matches |
| POST | `/api/v1/invoice-cases/{id}/ask-agent` | | Re-runs matching and the agent with the note as guidance. If the agent is off, it only re-matches. |

```bash
# Approve the proposal currently on a case
CASE=$(curl -s localhost:8000/api/v1/invoice-cases/<invoice_id>)
curl -s -X POST localhost:8000/api/v1/invoice-cases/<invoice_id>/approve \
  -H "Content-Type: application/json" \
  -d "{\"decision_id\": \"$(echo $CASE | jq -r .decision.decision_id)\",
       \"payload_hash\": \"$(echo $CASE | jq -r .decision.payload_hash)\",
       \"reviewer\": \"Divya Menon\", \"note\": \"3-way match verified\"}"
```

---

## Dashboard numbers

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/overview?hours=24` | KPIs for a window (1–168 h): `received`, `received_by_channel`, `recent_by_status`, `review_by_reason`, `held_total`, `open_signals`, `median_seconds_by_channel`, invoice case counts, `llm_window` / `llm_all_time` (calls, ok, failed, tokens, cost) |
| GET | `/api/v1/overview/incoming?limit=&channel=&problems=&type=&problem=` | The latest incoming records, with an optional problems-only view |
| GET | `/api/v1/stats` | Record counts plus `invoices_awaiting`, `failed_open` and `alerts_open` (used for the sidebar badge) |
