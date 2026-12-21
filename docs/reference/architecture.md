# Architecture and design

Why the service is built the way it is: the problem, the client's rules and where each is enforced, the overall flow, the design decisions, and the known limits.

## The problem

Orvane's AP team matches each supplier invoice against three other documents:

* the **purchase order (PO)**: what was ordered, at what price
* the **goods receipt (GR)**: what actually arrived
* the **contract**: the agreed price, which an amendment may have changed

Most invoices match. The rest take most of the team's time, and each has a different cause:

* a partial delivery
* a unit mismatch (boxes on the invoice, pieces on the PO)
* a price amendment the invoice already uses
* freight that a buyer approved by email
* a corrected invoice that replaces an earlier one
* a duplicate with its number written differently

The AP inbox also receives fraud, such as bank-change requests from look-alike domains, and documents that try to instruct an AI.

**What this service does:**

* **Code does every check that has a right answer.** This covers arithmetic, 3-way quantities in base units, price tolerance, freight, supplier master data and duplicates. Code is cheap, repeatable and auditable.
* **An AI agent runs only when a check fails.** It investigates with read-only tools and proposes one next action, with evidence.
* **Code then checks the agent's proposal.** The action must be allowed for the failed checks. Code computes the amount, not the model. Every cited record and quote must exist, and a freight approval must come from the right buyer.
* **A person approves or rejects every proposal,** including clean matches. Nothing changes money or supplier data without a named person.

Why this split: an LLM is good at finding the story in a messy case (*"this is the amended price, effective 1 December, see the amendment"*). It is the wrong tool for deciding whether ₹1,19,888.00 equals 6,000 × 12.40 + 4,000 × 6.80 + 18% tax. So the model explains and proposes, and code computes and enforces.

## The client's rules

| Rule | Where it is enforced |
|---|---|
| Price tolerance: **2% or ₹2,000, whichever is lower** (on the invoice's overcharge against the agreed value) | `PRICE_TOLERANCE` check, `app/matching/checks.py`. Parameters come from the `PRICE_TOLERANCE` matching rule in the ERP data. |
| Quantity: **no tolerance** | `QUANTITY_RECEIVED` / `QUANTITY_WITHIN_PO`, compared in the item's base unit after `UOM_CONVERSION` |
| Freight must be **on the PO, or approved in writing by the buyer** | `FREIGHT` check. The validator accepts an email only if it is inbound, from the PO's `buyer_email`, names the PO and covers the amount. |
| **Only the supplier master team** may change bank details, after calling a contact on file | The pipeline never applies a bank, IFSC, tax-ID or beneficiary change. ERP changes are held as `MASTER_DATA_CHANGE`; outside documents can never change master data. Invoices with a bank mismatch can only be routed to the supplier master team. |
| **A person approves** every change to money or supplier data | Every invoice proposal, including a code-proposed clean match, needs a named approver. Approval is bound to a `payload_hash`: if the facts change, the approval is refused (HTTP 409). |
| **Audit records are kept for 7 years** | `audit_logs.retain_until` and `invoice_actions.retain_until` default to `NOW() + 7 years`. Deletion is not enforced in this demo (see [known limits](#security-and-known-limits)). |

## How it works, in one picture

```mermaid
flowchart LR
    subgraph ERP["ERP channel (trusted)"]
        E1[ERP export<br/>JSON] --> E2[Code checks<br/>Layer A]
        E2 --> E3[Strict schema<br/>unknown keys = error]
        E3 --> E4[References must exist<br/>else fail fast]
        E4 --> E5[(Master data,<br/>POs, GRs, contracts)]
        E4 -. sensitive change .-> H1[Held for supplier<br/>master team]
    end

    subgraph EXT["External channel (untrusted)"]
        X1[Invoices, emails,<br/>anything] --> X2[Code checks<br/>Layer A]
        X2 -- hard finding --> R1[REJECTED + logged]
        X2 --> X3[Schema match]
        X3 --> X4[LLM guardrail<br/>Haiku, then Opus]
        X4 -- injection with<br/>verified quote --> R1
        X4 -- unsure --> H2[Guardrail review]
        X4 --> X5[LLM classify + extract<br/>only if no schema fits]
        X5 --> X6[(Invoices, emails,<br/>risk signals)]
    end

    X6 --> M[3-way match<br/>code]
    E5 --> M
    M -- clean --> P[Code proposes<br/>APPROVE_FULL]
    M -- no receipt yet --> W[Waits for GR]
    M -- exceptions --> A[AI agent<br/>read-only tools]
    A --> V[Code validates<br/>the proposal]
    P --> Q[Review queue]
    V --> Q
    Q --> Person((Person approves,<br/>rejects, routes, emails))
```

Every step writes an audit row with a shared `trace_id`. The **Activity** screen shows each document's path through these steps, including which steps called a model and what that call cost.

## Design decisions

| Decision | Why | Cost |
|---|---|---|
| Two channels, chosen by endpoint | A document can't claim to be ERP data; trust follows the path, not the content | Two sets of endpoints and screens |
| Code before model, everywhere | Deterministic checks are cheap, testable and auditable; most documents never need Opus | More code to maintain |
| Haiku first, Opus only on doubt | Most clean documents cost one small call | Two prompts to keep in step |
| The model sees only free text | Smaller attack surface and lower cost | The model can't spot an odd amount (code does) |
| Injection ≠ fraud | Fraud must reach a person; it isn't an attack on the model | Two concepts for reviewers |
| The agent picks a basis, code computes the amount | No model arithmetic in a payment | Fewer, fixed amount options |
| Every proposal needs a person, even clean ones | The client's rule; also a natural place to learn trust before automating | Reviewer time on easy cases |
| Approval bound to a payload hash | No approving a proposal whose facts changed | An occasional 409 and re-match |
| Fail fast on missing ERP parents | A clear error naming the template beats a long retry window | ERP feeds must send parents first (or in the same upload) |
| Refusals and errors go to review, no fallback model | For a guardrail, a person is the safer fallback | Some reviewer time when the API is down |
| Postgres as the queue (`FOR UPDATE SKIP LOCKED`) | One dependency; safe across processes | Polling; fine at this scale |
| Screens poll every 3 s | Simple and robust | Server-Sent Events would scale better |

## Security and known limits

**What is protected**

* **Secrets.** Secrets live only in `.env`, which `.gitignore` and `.dockerignore` exclude. Compose passes the key in at runtime, never at build time. `.env.example` holds placeholders only.
* **Network.** Both published ports (API and Postgres) bind to `127.0.0.1`. The API reaches Postgres over the private compose network.
* **Untrusted input.**
  * Size limits apply before parsing, and hard code checks run before any model call.
  * Instructions can't hide in ID or amount fields, because the schema rejects them.
  * Reserved keys are pruned and flagged.
  * The model sees only free text, and a model rejection needs a verified quote.
* **Money.**
  * Code computes every amount, and the agent's tools are read-only.
  * A person approves every payment, bound to a `payload_hash` (stale approvals get 409).
  * Receipts are allocated, so a delivery can't be paid twice.
  * Bank details are never changed by the pipeline.

**Known limits** (this is a demo, not production)

| Limit | Impact | What production would need |
|---|---|---|
| **No authentication or roles** | The reviewer name is typed, not verified; anyone on localhost can approve | SSO, roles (AP approver, buyer, supplier master, auditor), segregation of duties |
| **Email sender is not authenticated** | A spoofed buyer email (eval case G14) can approve freight | SPF/DKIM/DMARC results from the mail gateway, stored on `emails` and required by the validator |
| **JSON only** | No PDF or image invoices | OCR or document AI in front of the extractor, with the same evidence check |
| **No payment or ERP write-back** | `PAYMENT_RELEASED` is a status only | Integration with the payment run and ERP |
| **Retention is recorded, not enforced** | Nothing deletes rows after 7 years, and rows are not immutable | Scheduled purge, append-only storage or WORM backup |
| **Outbound email is stored, not sent** | | A mail integration with approval |
| **ERP free text is not screened by an LLM** | A poisoned ERP description reaches the agent as data | Accepted: the ERP is trusted and the agent treats all text as data |
| **Regex fraud detectors favour recall** | Some false positives (e.g. "bank details have *not* changed") | Accepted: signals are advisory |
| **Spend caps** | No daily budget on model calls | A budget guard in `app/llm/client.py` |
| **Single process** | The worker runs inside the API | Separate worker containers; the queue claim already supports it |

## Repository layout

```
app/
  main.py                 FastAPI app, page routes, startup (migrations, workers)
  config.py               settings from .env
  api/v1/                 REST endpoints: intake, records, review queue, invoice cases, templates, overview
  ingestion/              intake, splitter, hashing, worker, per-record pipeline
    guardrail/            rules.py (Layer A), llm_check.py (Layer B)
    classification/       schema_matcher.py, llm_classifier.py
    persistence/          handlers.py (store each type), detectors.py (fraud signals)
    evidence.py           extraction and quote verification
  matching/               facts snapshot, checks (3-way match), PO candidates
  agent/                  runner (tool loop), tools (read-only), policy, validate, schemas
  invoicing/              invoice worker, case runner, case view and reviewer actions
  llm/                    Anthropic client, prompt loader, output schemas
  models/                 SQLAlchemy models
  repositories/           all database access, audit writer, review and overview queries
  schemas/documents.py    the document formats (docs/reference/document-formats.md)
  web/                    Jinja templates, static JS/CSS, doc_templates/ (intake templates)
db/
  init.sql                baseline schema (first start)
  migrations/             001–004, applied by the API on startup
prompts/                  versioned prompts (guardrail, classification, extraction, agent)
eval/datasets/orvane25/   39-case evaluation dataset with ground truth
eval/datasets/po_search_test/  4 invoices with no PO number, for PO candidate search
tests/                    unit tests; tests/live/ for end-to-end tests against a running app
Dockerfile, docker-compose.yml, requirements.txt, .env.example
```

---

[← Documentation index](../README.md) · [Project README](../../README.md)
