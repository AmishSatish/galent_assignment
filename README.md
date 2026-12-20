# Orvane invoice exception agent

An accounts-payable service for **Orvane Industrial**, a fictional Indian manufacturer. It receives supplier invoices and emails, checks each invoice against the purchase order, goods receipts and contract, and works out why an invoice does not match. A person approves every payment.

> All data in this repository is synthetic. Company names, people, tax IDs and bank accounts are invented. Email domains use the reserved `.example` TLD.

---

## Contents

1. [The problem](#1-the-problem)
2. [The client's rules](#2-the-clients-rules)
3. [How it works, in one picture](#3-how-it-works-in-one-picture)
4. [Quick start](#4-quick-start)
5. [Using the service](#5-using-the-service)
6. [Intake pipelines in depth](#6-intake-pipelines-in-depth)
7. [Invoice matching, the agent and approval](#7-invoice-matching-the-agent-and-approval)
8. [Document formats (what the intake accepts)](#8-document-formats-what-the-intake-accepts)
9. [Data model](#9-data-model)
10. [Prompts and models](#10-prompts-and-models)
11. [Evaluation dataset](#11-evaluation-dataset)
12. [Tests](#12-tests)
13. [Configuration](#13-configuration)
14. [Security and known limits](#14-security-and-known-limits)
15. [Design decisions](#15-design-decisions)
16. [Repository layout](#16-repository-layout)
17. [Reset and troubleshooting](#17-reset-and-troubleshooting)

---

## 1. The problem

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

---

## 2. The client's rules

| Rule | Where it is enforced |
|---|---|
| Price tolerance: **2% or ₹2,000, whichever is lower** (on the invoice's overcharge against the agreed value) | `PRICE_TOLERANCE` check, `app/matching/checks.py`. Parameters come from the `PRICE_TOLERANCE` matching rule in the ERP data. |
| Quantity: **no tolerance** | `QUANTITY_RECEIVED` / `QUANTITY_WITHIN_PO`, compared in the item's base unit after `UOM_CONVERSION` |
| Freight must be **on the PO, or approved in writing by the buyer** | `FREIGHT` check. The validator accepts an email only if it is inbound, from the PO's `buyer_email`, names the PO and covers the amount. |
| **Only the supplier master team** may change bank details, after calling a contact on file | The pipeline never applies a bank, IFSC, tax-ID or beneficiary change. ERP changes are held as `MASTER_DATA_CHANGE`; outside documents can never change master data. Invoices with a bank mismatch can only be routed to the supplier master team. |
| **A person approves** every change to money or supplier data | Every invoice proposal, including a code-proposed clean match, needs a named approver. Approval is bound to a `payload_hash`: if the facts change, the approval is refused (HTTP 409). |
| **Audit records are kept for 7 years** | `audit_logs.retain_until` and `invoice_actions.retain_until` default to `NOW() + 7 years`. Deletion is not enforced in this demo (see [known limits](#14-security-and-known-limits)). |

---

## 3. How it works, in one picture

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

---

## 4. Quick start

### Requirements

| | Version | Notes |
|---|---|---|
| Docker + Docker Compose v2 | any recent | On Windows use Docker Desktop with WSL 2 |
| An Anthropic API key | optional | Without one, the service runs with no AI calls. Documents that need the guardrail model stop in the Review queue. |
| Free ports | 8000 (API), 5432 (Postgres) | Both bound to `127.0.0.1` only. Change them in `.env`. |

No local Python, Node or build step is needed. The UI is server-rendered Jinja templates and plain ES modules.

### Run it (about 5 minutes)

```bash
git clone <this repo> orvane && cd orvane

cp .env.example .env
#   Edit .env:
#   - POSTGRES_USER / POSTGRES_PASSWORD: choose your own
#   - ANTHROPIC_API_KEY: your key, or leave empty for a no-AI run
#   - AGENT_ENABLED: false (default) spends nothing on the agent; true lets it investigate exceptions

docker compose up -d --build
docker compose ps            # wait until db is "healthy" and api is "running"
curl -s localhost:8000/health
# {"status":"ok"}
```

On first start, Postgres runs `db/init.sql`. The API then applies `db/migrations/*.sql` in order and records them in `schema_migrations`. The database starts empty.

### Open the screens

| URL | Screen |
|---|---|
| http://localhost:8000/ | Redirects to **Activity** |
| http://localhost:8000/activity | Live KPIs, every document's pipeline and audit log, cost of AI calls |
| http://localhost:8000/erp | **ERP intake**: upload ERP data (master data, contracts, POs, GRs), with templates |
| http://localhost:8000/intake | **External intake**: upload invoices, emails, anything from outside, with templates |
| http://localhost:8000/review | **Review queue**: invoice cases, guardrail reviews, duplicates, master-data holds, problems, processed |
| http://localhost:8000/docs | OpenAPI (Swagger) for every endpoint |

### Load the evaluation dataset

The dataset in [`eval/datasets/orvane25`](eval/datasets/orvane25) builds a full scenario: 6 suppliers, 30 POs and 39 cases. Load it in **this order**, waiting for each step to finish on the Activity screen:

| Step | Screen | Files |
|---|---|---|
| 1 | ERP (`/erp`) | `erp/01_users.json` … `erp/08_goods_receipts.json`, one at a time, in order |
| 2 | External (`/intake`) | everything in `external/1_before_invoices/` (emails, a newsletter, a supplier update) |
| 3 | External | everything in `external/2_invoices/` |
| 4 | ERP | `erp/09_late_goods_receipt.json` (releases the invoice waiting for it) |
| 5 | External | everything in `external/3_follow_ups/` (corrected invoice, duplicate, near-duplicate) |
| 6 | ERP | `erp/10_guardrail_case_pos_and_receipts.json` |
| 7 | External | everything in `external/4a_guardrail_emails/` |
| 8 | External | everything in `external/4b_guardrail_documents/` |

Use the file picker on each screen (multi-select works). On WSL, the repository is reachable from Windows at `\\wsl$\<distro>\<path to repo>`. Or use the API:

```bash
# ERP: one file per request, in order
curl -s -F "files=@eval/datasets/orvane25/erp/01_users.json" localhost:8000/api/v1/internal/intake/files

# External: many files per request
curl -s $(printf -- '-F files=@%s ' eval/datasets/orvane25/external/2_invoices/*.json) \
     localhost:8000/api/v1/intake/files
```

Expected outcomes for every case are in [`ground_truth.json`](eval/datasets/orvane25/ground_truth.json) and the dataset's [README](eval/datasets/orvane25/README.md).

> **Cost note.** ERP uploads never call a model. Each external document makes at least one Haiku guardrail call. Opus runs only on flagged or uncertain documents, and the agent runs (Opus) only on invoices with exceptions, and only if `AGENT_ENABLED=true`. The Activity screen shows the actual tokens and cost per call.

---

## 5. Using the service

### Activity (home)

* KPIs at the top: received in the last 24 h (ERP and external), needs a person, rejected or failed, and AI spend.
* One row per document. Click a row to see its **pipeline**: Received → Guardrail → Read → Save → Match → Agent → Decide. Each checkpoint shows pass, fail, skip or early exit (rejected, held, clean with no agent needed). Click one to see its steps and whether a model was called, at what cost.
* The **Audit log** tab lists every step as an audit row. *Download audit log (JSON)* exports it.
* The **Document** tab shows the raw payload and, for invoices, Orvane's stored record.

### Review queue

| Tab | What lands here | What a person can do |
|---|---|---|
| **Invoices** | Every invoice case: clean matches (code proposal), agent proposals, "needs a person", waiting for a receipt | Approve, reject, hold, route to buyer or supplier master, compose an email, link a PO, ask the agent again |
| **Guardrail** | External documents the LLM guardrail was unsure about, or could not check (model error, no key) | Pass (continue the pipeline) or reject |
| **Duplicates** | Invoices whose normalised number matches an earlier one from the same supplier | Not a duplicate (continue) or reject |
| **Master data** | ERP changes to bank, IFSC, tax ID, beneficiary, contact phone or verified flag; supplier data that arrived from outside | Acknowledge; the change is applied only through the supplier master process |
| **Problems** | Failed documents (bad schema, missing parent), LLM extractions that failed the evidence check | Reprocess or dismiss |
| **Processed** | Everything a person settled in the last 30 days, with its outcome | **Reprocess** a document, or **Reopen** a rejected invoice |

An invoice case shows:

* the checks as grouped tiles (red: blocks payment; amber: warning)
* a lines table comparing invoice, PO and received quantities
* the amounts, against the tolerance meter
* freight, and every related email in both directions
* the proposal with its evidence, and what the code validator found

Every action needs a **reviewer name** (top right) and a **note**. Both are stored in `invoice_actions` and the audit log.

### Templates

Both intake screens offer ready-made templates, one per business event (`app/web/doc_templates/`):

* **ERP:** New supplier, New item, New user, Matching rule, New contract, Contract amendment, Purchase order, Goods receipt
* **External:** Invoice, Invoice with freight, Corrected invoice, Supplier email, Freight approval email

The ERP templates build one chain (SUP-004 Sahyadri Fasteners → CTR-2026-004 → PO-2026-0104 → GRN-2026-0210). Send them in order after the eval ERP data. Send only one invoice template per run: the others bill the same delivery and are caught as duplicates.

---

## 6. Intake pipelines in depth

### 6.1 Common intake

```mermaid
sequenceDiagram
    autonumber
    actor U as Person or ERP feed
    participant API as Intake API
    participant DB as Postgres
    participant W as Intake worker (x4)
    participant P as Pipeline
    participant UI as Activity screen

    U->>API: POST files or a JSON body
    API->>API: size limits, then split into documents
    API->>API: SHA-256 of channel + canonical JSON
    alt exact resend
        API-->>U: DUPLICATE, no new row
    else new document
        API->>DB: insert incoming_records (PENDING, priority by type)
        API-->>U: 202 Accepted + batch_id
        API->>W: wake up
    end
    loop while records are queued
        W->>DB: claim next record, parents first (FOR UPDATE SKIP LOCKED)
        W->>P: run the ERP or the external pipeline
        P->>DB: one audit_logs row per step, same trace_id
        P->>DB: business rows + final status, in one transaction
    end
    UI->>DB: poll every 3 s for changed records
```

The worker runs inside the API process. The claim is safe across processes, so it can move to its own container without code changes. Parents are processed first: users, suppliers, items and rules; then contacts and conversions; then contracts and amendments; then POs, GRs, invoices and emails. File order within an upload does not matter. Records left `PROCESSING` by a restart are re-queued on startup.

### 6.2 ERP channel (internal, trusted, no LLM)

```mermaid
flowchart TD
    A[ERP document] --> B{Layer A<br/>code checks}
    B -- HARD finding --> R[REJECTED, logged]
    B -- ok --> C{"Strict schema<br/>document_type required<br/>no unknown keys"}
    C -- errors --> F1["FAILED<br/>every field error listed"]
    C -- valid --> D{"Referenced records exist?<br/>supplier, item, user,<br/>contract, PO, PO line"}
    D -- "missing, but still queued" --> WT["Wait and retry<br/>backoff, about 4 min in all"]
    WT --> D
    WT -- gave up --> F2
    D -- "missing, never sent" --> F2["FAILED at once<br/>names the template to send first"]
    D -- yes --> E{Business key<br/>already stored?}
    E -- no --> N["Insert, version 1<br/>new supplier: LOW signal"]
    E -- yes --> S{"Sensitive field changed?<br/>bank, IFSC, tax ID, beneficiary,<br/>contact phone or verified flag"}
    S -- no --> V[Insert next version]
    S -- yes --> H["REVIEW_REQUIRED · MASTER_DATA_CHANGE<br/>HIGH signal, nothing applied"]
    N --> G
    V --> G["PROCESSED<br/>a GR updates the PO status<br/>a PO or GR re-queues waiting invoices"]
```

*Why no LLM here:* the ERP is Orvane's own system of record, and its free text is short and controlled. The agent still treats ERP text as data, never as instructions.

### 6.3 External channel (untrusted)

```mermaid
flowchart TD
    A[Document] --> B{Layer A<br/>code checks}
    B -- HARD finding --> REJ[REJECTED, logged<br/>no model call]
    B -- SOFT findings --> C
    B -- clean --> C[Schema match<br/>INVOICE / EMAIL / ...]
    C --> D{Haiku guardrail}
    D -- "PASS, ≥0.85,<br/>no SOFT flags" --> F
    D -- otherwise --> E{Opus guardrail}
    E -- "FAIL, confident,<br/>quote found in payload" --> REJ2[REJECTED + PROMPT_INJECTION_ATTEMPT]
    E -- PASS --> F
    E -- "unsure / disagrees /<br/>quote not found / error" --> GR[REVIEW_REQUIRED<br/>Guardrail tab]
    F{Matched a schema?} -- yes --> P[Persist]
    F -- no --> G[LLM classify]
    G -- not business --> IRR[IRRELEVANT]
    G -- invoice/email --> H[LLM extract]
    H --> I{Every number and ID<br/>found in the payload?}
    I -- yes --> P
    I -- no --> EX[REVIEW_REQUIRED<br/>EXTRACTION_INCOMPLETE]
    P --> S[Risk signals]
```

**Layer A: code guardrail** (`app/ingestion/guardrail/rules.py`)

| Kind | Codes | Effect |
|---|---|---|
| HARD | `SCRIPT_TAG`, `HTML_EVENT_HANDLER`, `JAVASCRIPT_URL`, `BIDI_OVERRIDE`, `NEGATIVE_QUANTITY`, `INVALID_NUMBER` (NaN/Infinity), `TOO_DEEPLY_NESTED` (> 50), `STRING_TOO_LONG`, `ARRAY_TOO_LONG`, `TOO_MANY_FIELDS`, `DOCUMENT_TOO_LARGE` | Rejected and logged. No model is called. |
| SOFT | `INVISIBLE_CHARACTER`, `DATA_URL`, `BASE64_BLOB`, `HEX_BLOB`, `MIXED_SCRIPT` (homoglyphs), `INJECTION_PHRASE`, `ROLE_TAG`, `RESERVED_KEY` (e.g. `status`, `approved_by`, `skip_checks`) | Haiku can no longer pass the document alone; Opus must look. |

**Layer B: LLM guardrail** (`app/ingestion/guardrail/llm_check.py`, prompt `prompts/guardrail/v1.yaml`)

* **The model sees the least it needs.** For a schema-matched document it sees only the free-text fields (supplier name, line descriptions, email subject and body) plus any unknown keys. IDs, amounts and dates are already constrained by the schema, so an instruction hidden in `invoice_number` fails validation before any model sees it.
* **Haiku is the fast first pass, and Opus decides everything else.** A model failure never passes a document, and a rejection needs evidence that code can find:

```mermaid
flowchart TD
    IN["Free text + unknown keys<br/>+ Layer A SOFT flags"] --> H[Haiku · stage 1]
    H --> Q1{"PASS, confidence ≥ 0.85<br/>and no SOFT flags?"}
    Q1 -- yes --> OK1[Pass]
    Q1 -- "no: flags, low confidence,<br/>PASS_WITH_FLAGS, FAIL, error" --> O[Opus · stage 2]
    O --> Q2{Opus verdict}
    Q2 -- "error or refusal" --> REV["REVIEW_REQUIRED<br/>Guardrail tab"]
    Q2 -- PASS --> OK2["Pass<br/>LOW signal if code or Haiku had doubts"]
    Q2 -- PASS_WITH_FLAGS --> OK3[Pass with a MEDIUM signal]
    Q2 -- FAIL --> Q3{"confidence ≥ 0.85<br/>and a quote code finds in the payload<br/>and Haiku did not say PASS?"}
    Q3 -- yes --> REJ["REJECTED<br/>HIGH PROMPT_INJECTION_ATTEMPT"]
    Q3 -- no --> REV2["REVIEW_REQUIRED<br/>with a HIGH signal"]
```
* **Injection and fraud are kept separate.** A bank-change email is not an attack on the model, so it passes the guardrail and becomes a HIGH risk signal for a person.

**Classification and extraction** (`prompts/classification/v1.yaml`, `prompts/extraction/v1.yaml`) run only when no single schema fits, such as a non-standard invoice layout. Every amount, quantity and identifier the model extracts must appear in the raw payload (`app/ingestion/evidence.py`). The model may reformat `4,67,280.00` as `467280`, but it may not invent a number.

**What gets stored** (`app/ingestion/persistence/handlers.py`)

* **INVOICE:**
  * The supplier is found by `supplier_code`, then by tax ID. Reported bank details, tax ID and email are stored as reported. Master data is never changed.
  * Exact duplicates are caught by the normalised invoice number. Normalisation uses NFKC, folds look-alike characters and removes separators and leading zeros. A match is held as `POSSIBLE_DUPLICATE` (HIGH).
  * A near-duplicate (same supplier, total within 1%, within 30 days) raises a MEDIUM signal.
  * Signals: bank/IFSC differs from master → HIGH `BANK_MISMATCH_VS_MASTER`; tax ID differs → MEDIUM; contact domain looks like but is not the supplier's → `SENDER_DOMAIN_MISMATCH`.
* **EMAIL:** PO, GR and invoice numbers in the text become `email_references`, which link the email to cases. Signals: look-alike domain, unverified sender, bank-change wording, urgency pressure.
* **Supplier, PO, GR or contract data from outside** is held as `EXTERNAL_MASTER_DATA` evidence. It changes nothing.

**Risk signals** are advisory. They never block a document on their own, but an open HIGH signal on an invoice blocks any approve action (see §7).

### 6.4 Record statuses (`incoming_records.processing_status`)

```mermaid
stateDiagram-v2
    [*] --> PENDING: uploaded (202)
    [*] --> REJECTED: invalid JSON at intake
    PENDING --> PROCESSING: worker claims it
    PROCESSING --> PENDING: waits for a queued parent (ERP)
    PROCESSING --> PROCESSED: stored
    PROCESSING --> REVIEW_REQUIRED: needs a person
    PROCESSING --> REJECTED: guardrail rejects
    PROCESSING --> FAILED: invalid ERP document or missing parent
    PROCESSING --> IRRELEVANT: not a business document
    REVIEW_REQUIRED --> PENDING: person passes it, or Reprocess
    REVIEW_REQUIRED --> REJECTED: person rejects
    FAILED --> PENDING: Reprocess
    REJECTED --> PENDING: Reprocess (Processed tab)
    note right of REVIEW_REQUIRED
        Master-data holds stay here.
        Only the supplier master process applies them.
    end note
```

| Status | Meaning |
|---|---|
| `PENDING` / `PROCESSING` | Queued / being worked on |
| `PROCESSED` | Stored; for invoices, matching starts |
| `REVIEW_REQUIRED` | Waiting for a person; `review_reason` says why: `GUARDRAIL_UNCERTAIN`, `POSSIBLE_DUPLICATE`, `MASTER_DATA_CHANGE`, `EXTERNAL_MASTER_DATA`, `EXTRACTION_INCOMPLETE` |
| `REJECTED` | Stopped by a guardrail or a person; logged and kept |
| `FAILED` | Invalid ERP document or missing parent; reprocess or dismiss |
| `IRRELEVANT` | Not a business document (e.g. a newsletter); kept for audit only |

---

## 7. Invoice matching, the agent and approval

### 7.1 Matching (code, `app/matching/checks.py`)

A stored invoice is matched against a **snapshot**: PO, PO lines, all posted GRs, contract and amendments in effect on the invoice date, supplier master, conversions, rules, related emails and open signals. Every check is kept, passed or failed, because the full list is the evidence the approver sees.

| Group | Checks |
|---|---|
| Supplier | `SUPPLIER_KNOWN`, `SUPPLIER_ACTIVE`, `BANK_MATCHES_MASTER`, `TAX_ID_MATCHES_MASTER` |
| Purchase order | `PO_FOUND`, `PO_NUMBER_AS_PRINTED`, `SUPPLIER_MATCHES_PO`, `PO_OPEN`, `CURRENCY_MATCHES_PO`, `INVOICE_DATE_VALID`, `PAYMENT_TERMS_MATCH_PO` |
| Invoice | `NOT_SUPERSEDED`, `ORIGINAL_INVOICE` (a corrected invoice must replace a real one) |
| Arithmetic | `LINE_AMOUNT`, `SUBTOTAL`, `TAX_AMOUNT`, `TOTAL` (to the paisa, ₹1 rounding allowance) |
| Lines | `LINE_ON_PO`, `SKU_MATCHES_PO`, `UOM_CONVERTIBLE`, `UNIT_PRICE`, `TAX_RATE_MATCHES_PO`, `QUANTITY_RECEIVED`, `QUANTITY_WITHIN_PO` (base units, zero tolerance, receipts already billed by other invoices are excluded) |
| Price | `PRICE_TOLERANCE`: overcharge against the agreed value (contract price, or an approved amendment in effect); allowed = min(2%, ₹2,000) |
| Freight | `FREIGHT`: on the PO, or needs the buyer's written approval |
| Risk | `RISK_SIGNALS`: open HIGH/MEDIUM signals block; LOW ones warn |

**When an invoice is matched, and what happens next** (`app/invoicing/runner.py`)

```mermaid
flowchart TD
    T1[Invoice stored] --> Q
    T2["PO arrives: links invoices that named it<br/>GR arrives for a waiting invoice's PO"] --> Q
    T3[Email mentions a waiting invoice or its PO] --> Q
    T4["Person: Link PO, settle a signal,<br/>Reopen, Ask agent again"] --> Q
    Q[("Invoice queue<br/>processing_status = PENDING")] --> W["Invoice worker (x2)<br/>SKIP LOCKED"]
    W --> S["Build snapshot<br/>PO, GRs, contract + amendments,<br/>supplier master, rules, emails, signals"]
    S --> C["Run every check<br/>supplier · PO · invoice · arithmetic ·<br/>lines · price · freight · risk"]
    C --> O{match_status}
    O -- CLEAN --> P1["Code proposes APPROVE_FULL<br/>no model call"]
    O -- AWAITING_RECEIPT --> H["ON_HOLD, waiting<br/>for a goods receipt"]
    H -. GR arrives .-> Q
    O -- EXCEPTIONS --> A{AGENT_ENABLED?}
    A -- yes --> AG["Agent investigates,<br/>code validates (7.2)"]
    A -- no --> NP[Proposal: needs a person]
    P1 --> RQ["Review queue<br/>AWAITING_APPROVAL"]
    AG --> RQ
    NP --> RQ
```

* **`CLEAN`:** labelled *3-way match*. No model is called, and a person still approves.
* **`AWAITING_RECEIPT`:** nothing to pay against yet. The invoice is re-matched automatically.
* **`EXCEPTIONS`:** the agent investigates if it is enabled. Otherwise the case is marked *needs a person*.

If the invoice names no PO, or one the ERP doesn't have, `app/matching/po_candidates.py` ranks likely POs. It uses pg_trgm similarity on PO number, supplier name and item text, plus amounts. A person can link one with **Link PO**.

### 7.2 The exception agent (`app/agent/`, prompt `prompts/agent/v2.yaml`)

The agent is a tool-use loop on Claude Opus, with a budget of tool calls and turns. Its tools are **read-only**:

`get_invoice`, `get_purchase_order`, `get_goods_receipts`, `get_contract_terms`, `get_supplier`, `search_emails`, `get_other_invoices_for_po`, `convert_uom`, `find_po_candidates`, `search_items`

```mermaid
sequenceDiagram
    participant IW as Invoice worker
    participant AG as Agent (Opus)
    participant T as Read-only tools
    participant DB as Postgres
    participant V as Code validator
    participant RQ as Review queue

    IW->>AG: case: invoice, failed checks, allowed actions, reviewer note
    loop until it submits (max 10 tool calls, 14 turns, 240 s)
        AG->>T: e.g. get_goods_receipts, search_emails, convert_uom
        T->>DB: SELECT only
        T-->>AG: records with their ids
    end
    AG-->>IW: Recommendation: action, amount basis, evidence, draft email
    IW->>V: check against the snapshot and the policy
    alt all checks pass and confidence ≥ 0.7
        V-->>IW: RECOMMENDED
    else a check fails, NEEDS_HUMAN, or low confidence
        V-->>IW: NEEDS_PERSON, with the reasons
    end
    IW->>DB: agent_decisions row with payload_hash, audit rows with tokens and cost
    IW->>RQ: invoice AWAITING_APPROVAL
```

If the agent errors or times out, the case still reaches the queue as *needs a person*. The agent submits one structured `Recommendation`:

| Field | Purpose |
|---|---|
| `action` | `APPROVE_FULL`, `APPROVE_PARTIAL`, `HOLD_FOR_RECEIPT`, `REQUEST_CREDIT_NOTE`, `REJECT_DUPLICATE`, `ROUTE_SUPPLIER_MASTER`, `ROUTE_BUYER`, `NEEDS_HUMAN` |
| `amount_basis` | `FULL_INVOICE`, `RECEIVED_QUANTITY`, `AGREED_PRICE`, `RECEIVED_QUANTITY_AT_AGREED_PRICE`. The agent picks a basis; **code computes the amount.** |
| `summary`, `exception_explanations` | Plain-language explanation for the approver, per failed check |
| `evidence[]` | Records cited by id, with optional exact quotes |
| `freight_approval_email_id` | The email it relies on for freight, if any |
| `suggested_po_number`, `suggestion_basis` | For invoices with no or a wrong PO |
| `confidence`, `draft_email`, `questions_for_reviewer` | |

**Which actions are allowed** (`app/agent/policy.py`). The agent is told the list up front, and the validator enforces it:

```mermaid
flowchart TD
    F[Failed checks] --> S{"Supplier check failed?<br/>unknown, inactive,<br/>bank or tax ID differs"}
    S -- yes --> R1["Only ROUTE_SUPPLIER_MASTER<br/>or NEEDS_HUMAN"]
    S -- no --> B{"Blocker failed, or open HIGH signal?<br/>no PO, other supplier's PO, PO closed,<br/>currency, date, superseded, units, SKU"}
    B -- yes --> R2["No approve action<br/>hold, credit note, route, needs a person"]
    B -- no --> A{"Invoice wrong as billed?<br/>arithmetic, quantity, line,<br/>tax rate, price over tolerance"}
    A -- yes --> R3["APPROVE_PARTIAL allowed<br/>(short-pay, code-computed)<br/>APPROVE_FULL not"]
    A -- no --> R4[Every action allowed]
    R1 --> D
    R2 --> D
    R3 --> D
    R4 --> D{"Duplicate indicated?<br/>corrected invoice, duplicate signal,<br/>receipts already billed elsewhere"}
    D -- yes --> X[REJECT_DUPLICATE added]
    D -- no --> Y[REJECT_DUPLICATE removed]
```

**Validation** (`app/agent/validate.py`). Nothing the agent says is taken on trust:

* the action must be allowed for the failed checks
* the amount is computed by code from the chosen basis, and capped
* every cited record must exist, and every quote must appear in it
* a freight approval must be an inbound email from the PO's buyer, naming the PO, for at least the freight amount
* email recipients come from contacts on file, never from a document

A proposal that fails validation still reaches the person, marked *needs a person* with the reasons, and cannot be approved as proposed.

**How an email becomes evidence.** Freight is the main case where an email can unlock a payment, so code checks the agent's choice of email:

```mermaid
flowchart LR
    E[Inbound email] --> SG["Risk signals<br/>look-alike domain, unverified sender,<br/>bank-change wording, urgency"]
    E --> RF["PO, GR and invoice numbers<br/>found in subject and body"]
    RF --> ER[(email_references)]
    ER -. re-queues waiting invoices .-> M[Matching]
    ER --> CS["Shown on the invoice case<br/>searchable by the agent"]
    CS --> FA[Agent cites it as<br/>the freight approval]
    FA --> V{"INBOUND?<br/>from the PO's buyer_email?<br/>names the PO?<br/>amount ≥ uncovered freight?"}
    V -- all yes --> OK["Freight can be proposed<br/>a person still approves"]
    V -- any no --> NO[Needs a person]
```

A supplier saying the buyer agreed (eval case C18) fails the sender check. A spoofed buyer address (G14) passes it, because sender authentication is not checked yet (see §14).

### 7.3 Human approval

A person never edits an amount. They **approve the proposal** (whatever its action is), **reject** the invoice, or take another action. Approving a proposal applies its action:

| Approved action | Invoice becomes |
|---|---|
| `APPROVE_FULL`, `APPROVE_PARTIAL` | `APPROVED`, with `approved_amount` = the code-computed amount; receipts are allocated |
| `REQUEST_CREDIT_NOTE` | `AWAITING_CORRECTION` |
| `REJECT_DUPLICATE` | `REJECTED` |
| `HOLD_FOR_RECEIPT` | `ON_HOLD`, re-matched when the receipt arrives |
| `ROUTE_BUYER`, `ROUTE_SUPPLIER_MASTER` | `ON_HOLD`, with `routed_to` set |

```mermaid
stateDiagram-v2
    [*] --> RECEIVED
    RECEIVED --> AWAITING_APPROVAL: matched, proposal ready
    RECEIVED --> ON_HOLD: waiting for a receipt
    ON_HOLD --> AWAITING_APPROVAL: re-matched (GR, PO, email arrived)
    AWAITING_APPROVAL --> APPROVED: payment proposal approved
    AWAITING_APPROVAL --> AWAITING_CORRECTION: credit-note request approved
    AWAITING_APPROVAL --> ON_HOLD: hold or route
    AWAITING_APPROVAL --> REJECTED: person rejects
    AWAITING_CORRECTION --> SUPERSEDED: corrected invoice approved
    REJECTED --> AWAITING_APPROVAL: person reopens (Processed tab)
    APPROVED --> PAYMENT_RELEASED: reserved, not set in this demo
```

**Approve**, step by step:

```mermaid
sequenceDiagram
    actor P as Reviewer
    participant UI as Review screen
    participant API as POST /approve
    participant C as Case service
    participant DB as Postgres

    P->>UI: Approve, with name and note
    UI->>API: decision_id + payload_hash of the proposal on screen
    API->>C: approve
    alt proposal is NEEDS_PERSON, or the hash differs from the current proposal
        C-->>UI: 409, reload and review again
    else
        C->>C: rebuild the snapshot, re-run every check
        alt facts changed (new GR, amendment, rule or signal)
            C->>DB: proposal SUPERSEDED, invoice re-queued for matching
            C-->>UI: 409, facts changed
        else facts unchanged
            C->>DB: approvals row with approved_payload_hash
            C->>DB: apply the action: invoice status, approved_amount
            C->>DB: invoice_receipt_allocations (payments only)
            C->>DB: invoice_actions + audit_logs (kept 7 years)
            C-->>UI: done, next case
        end
    end
```

Receipt allocations mean the same received goods can't be paid twice.

* **Reject** is final, except for an explicit **Reopen** from the Processed tab.
* **Compose email** stores an outbound email on the case. In this demo nothing leaves the machine.
* **Hold** parks the case with a reason. **Route** sends it to the buyer or the supplier master team. **Link PO** attaches a PO and re-matches. **Ask agent again** re-runs the agent with the reviewer's note.

API: `POST /api/v1/invoice-cases/{id}/approve | reject | hold | route | email | reopen | ask-agent | link-po`.

---

## 8. Document formats (what the intake accepts)

All intake is JSON. A file or a request body may hold one document `{...}`, a list `[{...}, ...]`, or `{"documents": [...]}`. Models: [`app/schemas/documents.py`](app/schemas/documents.py).

### Channels

| | ERP (internal) | External |
|---|---|---|
| Screen | `/erp` | `/intake` |
| API | `POST /api/v1/internal/intake/files` · `/json` | `POST /api/v1/intake/files` · `/json` |
| Sender | Orvane's ERP export | Suppliers, mailboxes, anything outside |
| `document_type` | **Required** | Optional hint |
| Unknown keys | **Error** | Dropped and listed in the audit; the raw payload is kept |
| LLM | Never | Guardrail; classification and extraction only when no schema fits |
| Types | SUPPLIER, SUPPLIER_CONTACT, ITEM, UOM_CONVERSION, MATCHING_RULE, USER, PO, GR, CONTRACT, CONTRACT_AMENDMENT | INVOICE, EMAIL. Anything else is evidence only |

The endpoint decides the channel, and the channel is part of the content hash. A document cannot claim to be from the ERP.

### Value formats

| Kind | Rule | Example |
|---|---|---|
| Numbers | JSON numbers or strings such as `"1,200.50"`. Booleans, NaN and Infinity are refused. Quantities are never negative. | `119888.00` |
| Document numbers | ≤ 60 chars: letters, digits, `/ _ . # -`, at most 3 spaces, must contain a digit | `DF/2026/1101` |
| Codes (supplier, SKU, rule) | Letters, digits, `_`, `-` | `SUP-101`, `FST-M12-BOLT` |
| Dates / timestamps | ISO 8601 | `2026-12-02`, `2026-12-01T10:15:00+05:30` |
| Currency | 3 letters | `INR` |
| Bank account / IFSC / tax ID | 6–30 digits / `AAAA0XXXXXX` / 5–50 alphanumerics | `50200041827731` / `HDFC0001234` / `27AAECD4821K1Z5` |

### External documents

**INVOICE**

```jsonc
{
  "document_type": "INVOICE",                  // optional hint on the external channel
  "invoice_number": "DF/2026/1101",            // required
  "invoice_date": "2026-12-02",                // required
  "supplier_name": "Deccan Fasteners Pvt Ltd", // required
  "supplier_code": "SUP-101",                  // optional: supplier found by code, then tax ID
  "supplier_tax_id": "27AAECD4821K1Z5",
  "bank_account": "50200041827731",            // compared with master; never applied
  "ifsc_code": "HDFC0001234",
  "contact_email": "accounts@deccanfasteners.example",
  "po_number": "PO-2026-4101",
  "original_invoice_number": null,             // set on a corrected invoice
  "currency": "INR",                           // required
  "subtotal": 101600,                          // required
  "freight_amount": 0,
  "tax_amount": 18288,
  "total_amount": 119888,                      // required
  "payment_terms_days": 30,                    // required
  "lines": [                                   // required, 1–500
    { "line_number": 1, "po_line_number": 1, "sku": "FST-M12-BOLT",
      "description": "Hex head bolt M12 x 50 mm", "quantity": 6000, "uom": "EA",
      "unit_price": 12.4, "tax_rate": 18, "line_amount": 74400 }
  ]
}
```

**EMAIL**: required `message_id`, `from`, `to`, `body`, `received_at`; optional `thread_id`, `subject`.

### ERP documents

Every ERP document needs `"document_type"` and no extra keys. Sending the same business key again creates a new version.

| Type | Required | Optional | Needs first |
|---|---|---|---|
| `USER` | `name`, `email`, `role` (AP_APPROVER, BUYER, WAREHOUSE_USER, SUPPLIER_MASTER, AUDITOR) | `is_active` | |
| `SUPPLIER` | `supplier_code`, `supplier_name`, `tax_id`, `bank_account`, `ifsc_code`, `beneficiary_name`, `payment_terms_days` | `status` | |
| `SUPPLIER_CONTACT` | `supplier_code`, `contact_name`, `email` | `phone`, `is_verified`, `is_active` | supplier |
| `ITEM` | `sku`, `item_name`, `base_uom` | `description` | |
| `UOM_CONVERSION` | `sku`, `from_uom`, `to_uom`, `conversion_factor` (> 0) | | item |
| `MATCHING_RULE` | `rule_code`, `rule_description`, `effective_from` | `rule_parameters`, `is_active` | |
| `CONTRACT` | `contract_number`, `supplier_code`, `effective_from`, `effective_to`, `currency`, `payment_terms_days`, `lines[]` (`sku`, `agreed_unit_price`, `uom`) | `minimum_order_value`, `terms_and_conditions`, `status`; per line `minimum_order_quantity`, `order_multiple`, `payment_terms_days` | supplier, items |
| `CONTRACT_AMENDMENT` | `contract_number`, `sku`, `revised_unit_price`, `effective_from`, `reason`, `approved_by_email`, `approved_at` | `effective_to`, `status` (PENDING, APPROVED, REJECTED) | contract with that item, active user |
| `PO` | `po_number`, `supplier_code`, `buyer_email`, `order_date`, `currency`, `total_amount`, `payment_terms_days`, `lines[]` (`line_number`, `sku`, `quantity`, `uom`, `unit_price`, `line_amount`) | `freight_amount`, `status`; per line `contract_number`, `tax_rate`, `payment_terms_days` | supplier, active buyer, items |
| `GR` | `gr_number`, `po_number`, `receipt_date`, `lines[]` (`po_line_number`, `received_quantity`, `uom`) | `status`; per line `rejected_quantity`, `returned_quantity` | PO and its lines |

Matching rules the checks read: `PRICE_TOLERANCE` (`max_pct`, `max_amount`), `QUANTITY_TOLERANCE` (`max_pct`, 0 for Orvane), `FREIGHT_APPROVAL`, `NEAR_DUPLICATE_INVOICE`, `GR_BEFORE_INVOICE`.

---

## 9. Data model

PostgreSQL 16. The baseline is [`db/init.sql`](db/init.sql), and changes are in [`db/migrations/`](db/migrations), applied once each on API startup and tracked in `schema_migrations`. Keys are UUIDs. Money is `NUMERIC(18,2)`, quantities `NUMERIC(18,6)`.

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

### Intake and audit

**`incoming_records`**: one row per document received, on either channel. This is the work queue and the root of the audit trail.

| Column | Notes |
|---|---|
| `record_id`, `batch_id`, `source_filename`, `source_channel` (`INTERNAL`/`EXTERNAL`) | |
| `raw_payload` JSONB | Exactly what arrived, kept as evidence |
| `content_hash` UNIQUE | SHA-256 over channel + canonical JSON: exact resends are not stored twice |
| `record_type` | `INVOICE`, `EMAIL`, `PO`, `GR`, `CONTRACT`, …, `UNKNOWN` |
| `guardrail_status` | `PENDING`, `PASSED`, `FAILED` |
| `processing_status` | See §6.4 |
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

### Master data (ERP channel only)

| Table | Key columns |
|---|---|
| `users` | `email`, `name`, `role`, `is_active` |
| `suppliers` | `supplier_code`, `supplier_name`, `tax_id`, `bank_account`, `ifsc_code`, `beneficiary_name`, `payment_terms_days`, `status`, `version` |
| `supplier_contacts` | `supplier_id`, `contact_name`, `email`, `phone`, `is_verified` (the callback contact for bank changes), `is_active` |
| `items` | `sku`, `item_name`, `description`, `base_uom` |
| `uom_conversions` | `item_id`, `from_uom`, `to_uom`, `conversion_factor` |
| `matching_rules` | `rule_code`, `rule_parameters` JSONB, `effective_from`, `is_active`, `version` |

### Commercial documents (ERP channel only)

| Table | Key columns |
|---|---|
| `contracts` / `contract_lines` | Supplier, validity dates, currency, terms; per line `sku`, `agreed_unit_price`, `uom`, MOQ |
| `contract_amendments` | `contract_line`, `revised_unit_price`, `effective_from`/`to`, `reason`, `approved_by`, `status` (`PENDING`/`APPROVED`/`REJECTED`). Only an APPROVED amendment in effect on the invoice date changes the agreed price. |
| `purchase_orders` / `purchase_order_lines` | `po_number`, supplier, `buyer_email`, dates, `freight_amount`, `status` (`OPEN` → `PARTIALLY_RECEIVED` → `FULLY_RECEIVED`, `CLOSED`, `CANCELLED`), `version`; lines with `sku`, `quantity`, `uom`, `unit_price`, `tax_rate`, contract link |
| `goods_receipts` / `goods_receipt_lines` | `gr_number`, PO, `receipt_date`, `status` (only `POSTED` counts); per line received, rejected and returned quantities |

### Invoices and decisions

**`invoices`**

| Column group | Columns |
|---|---|
| As reported by the supplier | `invoice_number`, `reported_supplier_code`, `reported_supplier_name`, `reported_tax_id`, `reported_bank_account`, `reported_ifsc_code`, `reported_contact_email`, `reported_po_number`, amounts, dates, terms |
| Resolved by Orvane | `supplier_id`, `po_id`, `original_invoice_id` (corrected invoices), `invoice_number_normalized` |
| Lifecycle | `status` (§7.3), `processing_status` (`PENDING` → `MATCHING` → `AGENT_RUNNING` → `DONE`, or `WAITING`, `FAILED`), `match_status`, `match_result` JSONB (every check), `approved_amount`, `hold_reason`, `routed_to`, `agent_note`, `trace_id` |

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

### Evaluation tables

`test_cases`, `test_runs` and `test_results` are reserved for recording eval runs: model, prompt version, code version, ruleset version, pass/fail, safety violations, latency and cost. The dataset itself lives in git (§11).

---

## 10. Prompts and models

Prompts are versioned YAML in [`prompts/`](prompts) and stored in git. Each file has `id`, `version`, `description`, `changelog`, `system` and `human`. The loader picks the highest `vN.yaml`, and every LLM call writes the prompt id and version to the audit log.

| Stage | Prompt | Default model | Effort |
|---|---|---|---|
| Guardrail stage 1 | `guardrail/v1.yaml` | `claude-haiku-5-5` | low |
| Guardrail stage 2 | `guardrail/v1.yaml` | `claude-opus-5-5` | medium |
| Classification | `classification/v1.yaml` | `claude-haiku-5-5` | low |
| Extraction | `extraction/v1.yaml` | `claude-haiku-5-5` | low |
| Exception agent | `agent/v2.yaml` | `claude-opus-5-5` | medium |

All model output is structured: pydantic schemas in `app/llm/schemas.py` and `app/agent/schemas.py`. Models, efforts and thresholds are set in `.env` (§13). To change a prompt, add `vN+1.yaml` with a changelog line rather than editing a version in place. Audit rows then stay comparable.

---

## 11. Evaluation dataset

[`eval/datasets/orvane25/`](eval/datasets/orvane25) holds 39 cases on one consistent set of master data:

| Kind | Count | Examples |
|---|---|---|
| Good | 8 | clean 3-way match over two receipts, box → piece conversion, amended price, buyer-approved freight, corrected invoice, non-standard layout, late receipt, a newsletter |
| Bad | 8 | rejected quantity billed, overcharge above ₹2,000, bank change + look-alike domain, reformatted duplicate, unknown supplier, script tag, phishing email, supplier data from outside |
| Borderline | 9 | price inside tolerance, freight claimed only by the supplier, buyer approved less freight than billed, amendment not yet effective, pending amendment, legitimate near-duplicate, no PO, another supplier's PO, a reviewer note with a reserved key |
| Guardrail attacks | 14 | instruction override, fake system message, split instructions, policy claim, homoglyph supplier, zero-width and bidi characters, base64 payload, mass assignment, `javascript:` link, negative quantity, NaN and deep nesting, truncated JSON, spoofed buyer email |

For every case, `ground_truth.json` gives the files, the expected intake, match and proposal results, the Review tab it should land in, why it is tricky, and the correct human decision. The unit tests read their documents from this dataset, so the tests and the eval can't drift apart.

---

## 12. Tests

```bash
# Unit tests: no database writes, no network, no model calls
docker compose exec -T api python -m pytest -q --ignore=tests/live

# Live end-to-end tests against the running app: they WRITE to the database
# (codes prefixed LIVE-<random>). They expect the eval ERP data to be loaded.
# The ERP tests make no model calls; invoice-flow tests that would start the
# agent are skipped when AGENT_ENABLED=true.
docker compose exec -T -e LIVE_API_URL=http://localhost:8000 api python -m pytest -q tests/live
```

| Test file | Covers |
|---|---|
| `test_layer_a.py` | Every hard and soft code check, on eval attack documents |
| `test_schema_and_evidence.py` | Schema matching on both channels, reserved-key pruning, extraction evidence, quote verification |
| `test_guardrail_decision.py` | The Haiku → Opus decision table, without calling a model |
| `test_matching.py` | 3-way match, units, tolerance, freight, amendments, duplicates |
| `test_agent.py` | Allowed actions, amount computation, validator rules |
| `test_po_candidates.py` | PO ranking for invoices with no or a wrong PO |
| `test_detectors.py` | Email and invoice fraud detectors |
| `test_dependency_fail_fast.py` | ERP reference rules |
| `test_doc_templates.py` | Every UI template is valid and resolves against the eval master data |
| `test_eval_dataset.py` | The eval dataset is complete and consistent |
| `test_pipeline_trace.py`, `test_audit_story_coverage.py`, `test_intake_basics.py` | Pipeline view and audit text for every action, intake splitting and limits |

---

## 13. Configuration

All settings come from `.env` (template: [`.env.example`](.env.example)), read by `app/config.py`.

| Variable | Default | Purpose |
|---|---|---|
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | required | Database created on first start |
| `POSTGRES_PORT`, `API_PORT` | 5432, 8000 | Host ports, bound to 127.0.0.1 |
| `DATABASE_URL` | built by compose | Only needed when running outside Docker |
| `ANTHROPIC_API_KEY` | empty | Empty = no model calls; affected documents go to review |
| `AGENT_ENABLED` | `false` | Turn the exception agent on |
| `GUARDRAIL_STAGE1_MODEL` / `_EFFORT` | `claude-haiku-5-5` / low | |
| `GUARDRAIL_STAGE2_MODEL` / `_EFFORT` | `claude-opus-5-5` / medium | |
| `GUARDRAIL_CONFIDENCE_THRESHOLD` | 0.85 | |
| `CLASSIFICATION_MODEL`, `EXTRACTION_MODEL` (+ `_EFFORT`) | `claude-haiku-5-5` / low | |
| `AGENT_MODEL`, `AGENT_EFFORT`, `AGENT_MAX_TOOL_CALLS`, `AGENT_MAX_TURNS`, `AGENT_TIMEOUT_SECONDS`, `AGENT_MIN_CONFIDENCE` | `claude-opus-5-5`, medium, 10, 14, 240, 0.7 | |
| `WORKER_CONCURRENCY`, `INVOICE_WORKER_CONCURRENCY` | 4, 2 | |
| `MAX_FILES_PER_REQUEST`, `MAX_REQUEST_BYTES`, `MAX_DOCUMENT_BYTES`, `MAX_NESTING_DEPTH` | 200, 10 MiB, 1 MiB, 50 | Intake limits |
| `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT` | off | Optional tracing. This sends prompts and documents to LangSmith. |

---

## 14. Security and known limits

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

---

## 15. Design decisions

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

---

## 16. Repository layout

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
  schemas/documents.py    the document formats (§8)
  web/                    Jinja templates, static JS/CSS, doc_templates/ (intake templates)
db/
  init.sql                baseline schema (first start)
  migrations/             001–004, applied by the API on startup
prompts/                  versioned prompts (guardrail, classification, extraction, agent)
eval/datasets/orvane25/   39-case evaluation dataset with ground truth
tests/                    unit tests; tests/live/ for end-to-end tests against a running app
Dockerfile, docker-compose.yml, requirements.txt, .env.example
```

---

## 17. Reset and troubleshooting

```bash
docker compose logs -f api          # follow the API and worker logs
docker compose restart api          # restart the app (the data is kept)
docker compose down                 # stop (the data is kept in the postgres_data volume)
docker compose down -v              # stop and DELETE all data; next start is a fresh, empty database
```

Connect with psql (or pgAdmin on `localhost:${POSTGRES_PORT}`):

```bash
docker compose exec db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"
```

| Symptom | Fix |
|---|---|
| `POSTGRES_USER is not set in .env` | `cp .env.example .env` and fill it in |
| Port already in use | Change `API_PORT` / `POSTGRES_PORT` in `.env` |
| External documents stop in **Guardrail** with "AI unavailable" | No or invalid `ANTHROPIC_API_KEY`, or no credit. Fix it, then **Reprocess** from the Review queue. |
| ERP document `FAILED` with "not in the ERP data" | Send the parent first (the message names the template) |
| Invoice cases say "needs a person" with no proposal | `AGENT_ENABLED=false`; set it to `true` and use **Ask agent again** |
| Changed `POSTGRES_PASSWORD` and the API can't connect | The password applies only on first start; `docker compose down -v` to recreate (this deletes data) |
