# Matching, the agent and approval

What happens to an invoice after it is stored: the deterministic 3-way match, the exception agent and the code that checks it, how emails become evidence, and how a person approves.

## Matching (code, `app/matching/checks.py`)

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
    A -- yes --> AG["Agent investigates,<br/>code validates (below)"]
    A -- no --> NP[Proposal: needs a person]
    P1 --> RQ["Review queue<br/>AWAITING_APPROVAL"]
    AG --> RQ
    NP --> RQ
```

* **`CLEAN`:** labelled *3-way match*. No model is called, and a person still approves.
* **`AWAITING_RECEIPT`:** nothing to pay against yet. The invoice is re-matched automatically.
* **`EXCEPTIONS`:** the agent investigates if it is enabled. Otherwise the case is marked *needs a person*.

If the invoice names no PO, or one the ERP doesn't have, `app/matching/po_candidates.py` ranks likely POs. It uses pg_trgm similarity on PO number, supplier name and item text, plus amounts. A person can link one with **Link PO**.

## The exception agent (`app/agent/`, prompt `prompts/agent/v2.yaml`)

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

A supplier saying the buyer agreed (eval case C18) fails the sender check. A spoofed buyer address (G14) passes it, because sender authentication is not checked yet (see [known limits](architecture.md#security-and-known-limits)).

## Human approval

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

[← Documentation index](../README.md) · [Project README](../../README.md)
