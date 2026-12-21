# Design notes: Orvane invoice exception agent

Amish Satish · December 2026 · two-page summary; the pages in `docs/reference/` have the detail.

**Problem.** Orvane's Accounts Payable (AP) team receives 4,000 invoices a month. About 900 of them fail the match against the purchase order (PO) and goods receipt, and each takes about 25 minutes of manual investigation. **Approach.** Code does every check that has a right answer. An AI agent investigates only the exceptions and proposes one action, with evidence. Code validates that proposal, and a person approves every change to money or supplier data.

## 1. Architecture

```mermaid
flowchart LR
    subgraph EXT["External channel (untrusted)"]
        X1[Invoices, emails] --> X2[Code checks]
        X2 --> X3[Haiku screen]
        X3 -. doubt .-> X4[Opus second look]
        X3 --> X5[Extract only if<br/>no schema fits]
        X4 --> X5
    end
    subgraph ERP["ERP channel (trusted)"]
        E1[ERP export] --> E2[Strict schema,<br/>references must exist]
    end
    X2 -- hard finding --> R[Rejected]
    X4 -- verified injection --> R
    E2 -. bank or master change .-> H[Held for supplier<br/>master team]
    X5 --> DB[(PostgreSQL)]
    E2 --> DB
    DB --> M[3-way match<br/>code]
    M -- no receipt yet --> W[Waits, re-matches]
    M -- no PO --> C[PO shortlist]
    M -- exceptions --> A[Opus agent<br/>read-only tools]
    A --> V[Code validator]
    M -- clean --> Q[Review queue]
    C --> Q
    V --> Q
    Q --> P((Person<br/>approves))
```

* **Trust follows the channel, not the content.** ERP data arrives on its own endpoints with a strict schema. Everything else is untrusted and is screened before any model reads it.
* **One service and one database.** FastAPI and PostgreSQL 16 run in Docker. Postgres holds the data and the job queue (`FOR UPDATE SKIP LOCKED`). Every step writes an audit row with a shared `trace_id`, and each row carries a `retain_until` date seven years out.
* **Models.** Claude Haiku 5.5 screens every external document and classifies or extracts the rare one that fits no schema. Claude Opus 5.5 takes a second look when the screen is unsure, and investigates exceptions.

## 2. Assumptions

* Input is JSON: ERP exports and supplier documents. PDFs would need an OCR step in front of the extractor.
* ERP data is trusted; everything else is not. Email sender identity can't be verified from uploaded JSON.
* One currency (INR) per invoice and PO. The tax rate is printed on each line. An invoice references at most one PO.
* Volumes are Orvane's: 4,000 invoices and 900 exceptions a month, at 25 minutes each.
* Costs use Claude list prices (Haiku $0.10 / $0.50, Opus $4 / $20 per million input / output tokens) at ₹85 = $1.
* A person approves every action on money or master data (the client's rule), so nothing is paid automatically.
* All data is synthetic. The eval takes "today" as 20 December 2026.

## 3. Trade-offs

| Decision | What it buys | What it costs |
|---|---|---|
| Code before the model, everywhere | Deterministic, cheap, testable, auditable | More code to maintain |
| Haiku screen first; Opus only on doubt | A clean document costs about ₹0.02 to screen | Two prompts to keep in step |
| The model sees only free text | Smaller attack surface, fewer tokens | The model can't spot an odd amount; code does |
| The agent picks a basis; code computes the amount | No model arithmetic in a payment | A fixed set of amount options |
| A person approves even clean matches | The client's rule; builds trust data before automating | Reviewer time on easy cases |
| Approval locked to a hash of the evidence | No approving a case whose facts changed (HTTP 409) | An occasional re-match |
| Postgres as the job queue | One dependency; safe across many workers | Polling instead of push |
| Errors and refusals go to a person, with no fallback model | The safe default for a guardrail | Reviewer time during an API outage |

<!-- pagebreak -->

## 4. Security

| Protected today | Gap (needed for production) |
|---|---|
| Size limits and code checks run before any model call; hard findings are rejected with no AI | **No login or roles:** the approver's name is typed, not verified. Needs SSO, roles and segregation of duties |
| Instructions can't hide in ID or amount fields (schema); reserved keys like `status` are pruned and flagged | **Email sender not verified:** a spoofed buyer email can approve freight (eval case G14). Needs SPF/DKIM results from the mail gateway |
| A model rejection needs a quote that code finds in the payload; extracted values are checked against the source | **Retention recorded, not enforced:** nothing deletes rows after 7 years, and rows are not immutable. Needs a purge job and WORM storage |
| The agent has read-only tools and a fixed action list; code checks the action, the citations and the freight approver | **No spend cap** on model calls. Needs a daily budget guard and alerts |
| Code computes every amount; each goods receipt can be paid once; bank details are never changed by the pipeline | ERP free text is not screened by a model (accepted: the ERP is trusted and the agent treats all text as data) |
| Secrets only in `.env` (git-ignored); both ports bound to `127.0.0.1` | Outbound email is stored, not sent |

## 5. Cost per case

Measured from this system's own logs: 46 screens, 10 second looks and 20 agent runs on the eval data.

| Path through the system | Model calls | Measured cost per case |
|---|---|---|
| Clean invoice | Haiku screen (≈1,900 tokens in, 160 out) | $0.0003 ≈ **₹0.02** |
| Suspicious text | + Opus second look (≈2,000 in, 460 out) | + $0.017 ≈ **₹1.50** |
| Unusual layout | + Haiku classify and extract | + ≈ $0.0005 ≈ ₹0.04 (classify measured, extract estimated) |
| Exception | + Opus agent (≈20,400 in, 1,700 out; 3.4 tool calls; about 15 s) | + $0.116 ≈ **₹9.90** |

**Monthly**, assuming 10% of documents get a second look (the eval set, full of attacks, sent 22%):

| Volume | Screens | Second looks | Agent runs | Total |
|---|---|---|---|---|
| 4,000 invoices (900 exceptions) | $1 | $7 | $104 | **≈ $112 ≈ ₹9,500 a month** |
| 40,000 invoices (9,000 exceptions) | $11 | $70 | $1,040 | **≈ $1,120 ≈ ₹95,000 a month** |

The agent is about 93% of the cost. Prompt caching of its fixed prompt and tool list is the first lever. Hosting is not included.

## 6. Edge cases

| Covered (eval cases) | Skipped |
|---|---|
| **Matching:** delivery split across receipts (C01); boxes vs pieces (C02); invoice before the receipt waits and re-matches (C07); billed for rejected goods (C09); no PO or another supplier's PO, with a ranked shortlist that respects sizes (C23, C24, P1–P4) | **PDF or scanned invoices:** JSON only |
| **Price and freight:** price explained by an amendment (C03); 2% vs the ₹2,000 cap (C10, C17); amendment not yet effective or pending (C20, C21); freight approved, "agreed by phone", or over the approved amount (C04, C18, C19) | **Spoofed buyer email (G14):** documented, gets through |
| **Duplicates and corrections:** number reformatted (C12); same amount but a genuine second order (C22); corrected invoice replaces the original (C05) | **GST beyond rate, arithmetic and tax ID:** no GSTIN validity, e-invoice IRN, input-tax-credit or TDS checks; no MSME 45-day tracking |
| **Fraud and master data:** new bank details from a look-alike domain (C11, C15); master data sent on the public channel (C16); unknown supplier (C13) | **Credit and debit notes, advances, part payments** |
| **Attacks:** injected instructions, fake system message, split instruction, fake freight policy, look-alike letters, invisible and right-to-left characters, base64, forbidden fields, `javascript:` link, negative quantity, deep nesting, truncated JSON (G01–G13), plus C14 and C25 | **One invoice for several POs; non-PO invoices** (rent, utilities); **foreign currency** (must equal the PO's) |

## 7. Scaling to 40,000 invoices a month

* **Load.** About 1,800 invoices and 410 exceptions per working day, with peaks of roughly 250 invoices an hour. At about 15 s per agent run, one worker would need about 1.7 hours a day for the agent. Run 4–8 workers to keep each case's wait short and absorb peaks.
* **Compute.** Move the workers out of the API process into their own containers. The queue claim already supports several workers. The API is stateless and can scale behind a load balancer.
* **Database.** About 480,000 invoices and, at the measured 10 audit rows per document, 5 million audit rows a year (35 million over 7 years). Partition the audit and intake tables by month, archive old partitions to WORM storage for the 7 years, and add a read replica for reporting.
* **Model calls.** About 180 million agent input tokens a month: raise rate limits ahead of go-live. Cache the agent's fixed prompt and tools. Use the Batch API (half price) for any re-screening that isn't urgent. Add a daily spend cap with alerts.
* **Screens and operations.** Replace 3-second polling with server push, and paginate the queues. Monitor queue depth and age, cost per day, and how often reviewers agree with the agent.
* **People are the real limit.** 9,000 exceptions at 8 minutes each is about 1,200 hours, or 7.5 people. The next step is to route cases by type straight to buyers or the master team, and, once the pilot shows high agreement, add a faster approval path for low-risk categories. A person still signs off.

---

[← Documentation index](../README.md) · [Project README](../../README.md)
