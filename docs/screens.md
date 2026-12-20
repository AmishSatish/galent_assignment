# Screens

The UI is four screens plus a shared record drawer. It is server-rendered Jinja templates (`app/web/templates/`) with plain ES modules (`app/web/static/`). There is no build step and no framework.

| URL | Screen | Template · script |
|---|---|---|
| `/` → `/activity` | Activity & audit log (home) | `activity.html` · `activity.js` |
| `/review` | Review queue | `review.html` · `review.js`, `invoice_case.js` |
| `/erp` | ERP intake | `erp_intake.html` + `_upload.html` · `upload.js` |
| `/intake` | External data intake | `external_intake.html` + `_upload.html` · `upload.js` |
| `/docs` | OpenAPI (Swagger) for every endpoint | FastAPI |

## Design language

The screens are meant to be read at a glance, so the design does most of the explaining:

* **Colour means one thing everywhere.**
  * Green: passed or approved. Red: failed, rejected, or blocks payment. Amber: worth a look, or waiting. Blue: information or a recommendation.
  * Colour is never the only signal. Every status also has an icon and a word.
* **The same building blocks on every screen.**
  * The **pipeline map** (checkpoints with pass, fail, skip or early-exit marks) appears on Activity, in the drawer and on every invoice case.
  * **Badges** for statuses.
  * A **document view** that renders invoices, POs, GRs and emails as readable documents instead of raw JSON.
* **Detail on demand.** Lists show one line per item. Clicking a row opens the detail, clicking a check group opens its checks, and clicking a line opens its line checks. Longer sections (lines and amounts, the agent's work and history) are collapsed by default.
* **AI is always labelled.** Every step that called a model shows a ✦ tag with the model name and cost. Steps that didn't call a model have no tag, so you can see where AI was used and where it wasn't.
* **Every action is attributed.**
  * The **name button** (top right) sets the reviewer name, which is stored in the browser.
  * Every action needs a name and a note, and both go into the audit log.
  * Actions that change money or end a case ask for confirmation first. Afterwards a result dialog says what happened and what it was recorded as.
* **Live by default.** Screens refresh every 3 seconds (the *Live* dot, top right). New or changed rows flash briefly. Text you are typing survives a refresh.
* **Light and dark themes** (the moon/sun button). The sidebar collapses to icons, and both settings are remembered.

The sidebar groups the screens into **Monitor** (Activity, Review queue, which shows a count of open items) and **Intake** (ERP, External data).

---

## Activity & audit log (`/activity`)

The home screen. It shows everything that came in, on both channels, and what happened to it.

**KPI cards** (`GET /api/v1/overview`):

| Card | Shows | Click |
|---|---|---|
| Received · 24 h | Documents in, split ERP / External | |
| Needs a person | Open review items and invoice cases, with the largest reason | Opens the Review queue |
| Rejected or failed · 24 h | Rejected and failed counts; red when non-zero | Opens Review → Problems |
| AI spend | Total model cost, with successful and failed calls | Opens Review → Guardrail when calls failed |

**Filters:** channel (All / ERP / External), document type, status and a date range under *More*. Filters are kept in the URL, so a filtered view can be shared or bookmarked. **Reset** clears them, and **Pause** stops live refresh.

**Table:** *When · Document · Status · Remarks*, newest first, with **Load more** at the bottom. Status shows the record's status and, for invoices, the case state (e.g. *Awaiting approval*, *3-way match*). Rows update live (`GET /api/v1/records?updated_since=…`).

### The record drawer

Clicking any row, on any screen, opens the drawer (`GET /api/v1/records/{id}`). It has three tabs:

* **Summary.**
  * The **pipeline map**: *Received → Guardrail → Read → Save → Match → Agent → Decide* (ERP records stop at Save).
  * Each checkpoint is marked done, failed, skipped, held or exited, and early exits are labelled (*Rejected*, *Held for a person*, *Clean: no agent needed*, *Waiting for goods*). Click a checkpoint to see its steps, which model ran and what it cost.
  * Below the map: key facts (channel, file, type, review reason, open signals).
* **Document.**
  * The raw payload rendered as a document, with suspicious text highlighted.
  * For an invoice, *Orvane's record* is shown next to it: what was stored after matching, with the supplier and PO it resolved to.
* **Audit log.** Every audit row in plain language, in order: who or what acted (system, AI model, person), what changed and why. **Download audit log (JSON)** exports the full trail for the record.

---

## ERP intake (`/erp`)

For Orvane's own ERP data: master data, contracts, POs and goods receipts.

* **Banner:** *Restricted · privileged roles only*. It states the four rules of the channel:
  * strict format
  * references must exist
  * bank and tax changes are held
  * every upload is audited
* **Upload card:**
  * **Upload files**: drag and drop, or pick up to 200 files and 10 MB per upload.
  * **Paste JSON**: an editor with line numbers, a **Format** button and live error location.
  * A file or paste may hold one document, a list, or `{"documents": [...]}`. The screen counts the documents and their types before you submit.
* **Insert a template.** Eight templates, one per business event (`GET /api/v1/templates?channel=INTERNAL`):
  * New supplier, New item, New user, Matching rule, New contract, Contract amendment, Purchase order, Goods receipt.
  * Each template lists what it refers to that must already exist, and any caveats. These show above the editor.
  * If the editor already has content, you choose **Add to it** or **Replace**.
* **Side cards:** *What happens to each document* (the 5 steps of the ERP pipeline) and *Load order* (the four tiers, parents before children).
* **Recent uploads.** The last 20 uploads on this channel, from the screen or the API (`GET /api/v1/intake/batches`).
  * Columns: files, document count, outcome chips (accepted, copies, failed) and status.
  * Expand a row to see each document with a mini pipeline (*Received → Guardrail → Save*) showing where it stopped and why.
  * *Show all in Activity* opens Activity filtered to this channel.

## External data intake (`/intake`)

The same upload card, templates and recent uploads, for documents from outside.

* **Banner:** *Untrusted input · screened by code and AI*. It states:
  * documents are screened twice (code, then Haiku, then Opus when needed)
  * they never change ERP data
  * doubt goes to a person
  * each document uses AI credit
* **Five templates** (`channel=EXTERNAL`): Invoice, Invoice with freight, Corrected invoice, Supplier email, Freight approval email.
* **Side cards:**
  * *What happens to each document*: the 6 steps, with the two AI steps marked.
  * *What each document is checked against*: invoice → supplier, PO, bank details, earlier invoices; email → sender and the numbers it mentions; anything else → classified by AI.
* The mini pipeline per document is *Received → Guardrail → Read → Save*.

---

## Review queue (`/review`)

Everything that needs a person, plus what people have settled. A list on the left and the detail on the right. Tabs show live counts, and the open tab and item are kept in the URL. After an action, the next item opens automatically.

| Tab | Items (`GET /api/v1/review-queue`, `/invoice-cases`) | Filter chips | Actions |
|---|---|---|---|
| **Invoices** | Open invoice cases | All · Needs PO · Exceptions · Clean match · On hold | See *Invoice case* below |
| **Guardrail** | External documents the LLM guardrail was unsure about, or couldn't check | All · AI unavailable · AI unsure | **Release to pipeline** · **Reject**. Under the *AI unavailable* chip, **Re-run N** re-sends them all after confirming the estimated cost. |
| **Duplicates** | Invoices whose normalised number matches an earlier one | | **Not a duplicate · store it** · **Confirm duplicate · reject** |
| **Master data** | Held ERP changes to bank, IFSC, tax ID, beneficiary, contact phone or verified flag; supplier data from outside | | None: read-only. A table shows *On file now* vs *Requested*. Only the supplier master process may apply it. |
| **Problems** | Failed records, LLM extractions that failed the evidence check, and risk signals not attached to an invoice | All · Failed · Extraction · Alerts | Failed: **Reprocess** · **Dismiss**. Extraction: **Reprocess**. Alerts: **Acknowledge** · **Dismiss** |
| **Processed** | Everything settled in the last 30 days, with the outcome, who and when | All · Invoices · Documents | Documents: **Reprocess**. Rejected invoices: **Reopen** |

Each record item shows its document (highlighted where relevant), the reason it is here, and a note box for the audit log. Guardrail items show the model's **quoted evidence**. Failed items say how to fix them (e.g. *send the missing parent first, then Reprocess*).

### Invoice case

The detail of one invoice (`GET /api/v1/invoice-cases/{id}`), from top to bottom:

1. **Header:** invoice number, status badge, supplier, PO and total. **Activity** opens the record drawer.
2. **Settled banner** (closed cases only): approved, rejected or superseded, by whom, when, and the note.
3. **Pipeline map:** the same map as in the drawer.
4. **Proposal callout.**
   * Green: *3-way match, strong evidence*. Blue: *The agent recommends, and code checks passed*. Amber: *Needs a person*.
   * It shows the action and the amount, the reasoning, and anything **code refused** in the agent's proposal.
   * It shows the reviewer questions, and an **"If you approve:"** line listing exactly what will change: status, amount, receipt allocations, the invoice it supersedes.
5. **Check tiles.** One tile per group (Supplier, Purchase order, Invoice, Arithmetic, Lines, Price, Freight, Risk) with passed/total.
   * A red tile opens itself.
   * Each failed check shows *Expected* next to *On the invoice*.
6. **Which PO is this?** Shown only for invoices with no PO, or a PO the ERP doesn't have.
   * Code's ranked candidates, each with a score bar, the reasons, and a line-by-line mapping.
   * **Link to this PO**, or type a PO number.
7. **Risk signals.** Medium and high signals block approval until someone clicks **Acknowledge** (checked, still safe to pay) or **Dismiss** (not a concern). The invoice is then matched again.
8. **Lines and amounts** (collapsed).
   * A lines table with *Invoice*, *PO / agreed* and *Received* column groups. Wrong cells are red, and hovering one explains the difference. Click a row for its checks.
   * Below it: *Invoice total → Payable (received × agreed) = Difference*, a **tolerance meter** (overcharge against the allowed amount), the freight row, and the subtotal/tax/total with ✓/✕.
9. **Emails.**
   * Every email in both directions: received ones linked to the invoice or its PO, and sent ones.
   * **Compose** opens a form, pre-filled with the agent's draft if there is one. The recipient is a role (Supplier, Buyer, Supplier master), and the address on file is shown. A document can never supply the address.
10. **Agent's work and history** (collapsed).
    * Model, prompt version, confidence, cost, tokens and time.
    * The agent's explanation per check, the tools it used, and the evidence it cited, each marked *Verified* or *Not found* by code.
    * History of proposals and reviewer actions, and the received quantity committed to this invoice.
11. **Action bar.**
    * **Approve**, whose label names the effect: *Approve · pay ₹…*, or *Approve: Hold for receipt*. It is disabled when code refused the proposal.
    * **Reject**, **Hold**, **Route to buyer**, **Route to supplier master**.
    * **Ask the agent again**, which becomes **Match again** when the agent is off.
    * Rejected cases show **Reopen · match again** instead. Approved and superseded cases are locked.
