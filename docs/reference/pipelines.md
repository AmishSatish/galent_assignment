# Intake pipelines

How a document gets from an upload into the database: the shared intake and worker, the trusted ERP channel, the untrusted external channel with its two guardrail layers, and the statuses a record moves through.

## Common intake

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

## ERP channel (internal, trusted, no LLM)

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

## External channel (untrusted)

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

**Risk signals** are advisory. They never block a document on their own, but an open HIGH signal on an invoice blocks any approve action (see [matching and approval](matching-and-approval.md)).

## Record statuses (`incoming_records.processing_status`)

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

[← Documentation index](../README.md) · [Project README](../../README.md)
