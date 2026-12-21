# Decision log: working with my AI coding agent

Amish Satish · December 2026 · Claude Code in VS Code; raw session files are submitted separately.

**How I worked with it.** I set standing rules at the start and kept them for the whole build:

* The agent gives a detailed plan and builds nothing until I approve it.
* I make the commits.
* No live AI calls, and no spending API credit, without a cost quote first.
* It doesn't touch the backend once I've loaded test data.
* Synthetic data only.

Most of my corrections came from one question: *does this help Orvane's CFO trust the agent, and does it follow the client's rules?*

## Where I overruled or corrected the agent

| # | What the agent proposed or did | What I decided | Why (customer goal) |
|---|---|---|---|
| 1 | Coded **Reject** to throw away only the proposal, leaving the invoice "On hold". I caught it in the UI | Reject is final: the invoice is marked Rejected and moves to a Processed queue, where it can be reopened | An auditor must see an unambiguous outcome for every invoice |
| 2 | Had **no path for invoices without a PO number**. The agent could only look up a PO by its number. I spotted the gap | Ranked PO candidates in code: supplier, description similarity, sizes that must agree, quantity left, price, dates. A person confirms the link. I proposed pgvector; the agent argued for trigram search, because embeddings treat a 12 mm and a 16 mm rod as almost the same. I agreed | A common, slow exception in real AP, solved without extra model cost |
| 3 | While building the CFO deck, **said this PO search didn't exist** and listed it as a gap | Made it check the code, then had it write 4 new POs and 4 invoices with no PO number. I verified the right PO ranked first before it went on a slide | Nothing goes in front of the CFO unless it's been checked |
| 4 | Retried ERP documents with a missing parent (for example a PO for an unknown supplier) for **about 6½ minutes** | **Fail fast**, with a message naming the template to load first | The value is in the exception agent, not in robust ERP seeding |
| 5 | Twice proposed an **"Acting as" user picker with role checks**, plus Mailpit to really send email | Kept a typed reviewer name, recorded on every action. Emails are drafted and stored, not sent | Login was out of scope. The audit trail still shows who decided, and the demo stays simple |
| 6 | Proposed a **separate agent screen, a risk column, an Overview page and long explanatory text** | Folded it all into one case view. The pipeline shows each step coloured by who acted (AI, code or person), with the early exits. Explanations cut | "The design should explain itself": reviewers and auditors need to see the decision path at a glance |
| 7 | The **AI usage card showed $0**: it hid failed calls and left out the agent's runs | Show errors, count every model call, and show cost per call on each case | Cost per case is a CFO question; the figure has to be true |
| 8 | Built the **LLM-driven data generator service** I had first asked for, and kept a sample-data folder that duplicated the eval | I dropped both. Built a fixed 39-case eval set with ground truth (8 good, 8 bad, 9 borderline, 14 attacks) and pointed the tests at it | A repeatable eval needs fixed answers; less code, and no credit spent generating data |
| 9 | CFO deck priced AP time at **₹600/hr** and listed only the costliest risks | ₹375/hr blended, shown as a ₹300–500 range. Split the causes into "most frequent" and "most costly", and added the missing-PO case | The business case has to survive a CFO's first question |
| 10 | Estimated the AI cost from assumed token counts | Ran a read-only query on the logged calls. The design notes use **measured** costs (about ₹9.90 per exception, ₹0.02 per clean invoice) | Measured beats assumed |

## Where the agent was right and I changed my mind

* **Paying clean matches automatically.** I first asked for it, because it's standard practice in procure-to-pay. The agent pointed out that it breaks the client's rule that a person approves every change to money. I chose: code *proposes* approval with the evidence, and a person always approves.
* **Price rises explained by a contract amendment.** I asked whether the AI should verify these. The agent showed that code can verify them exactly (same item, effective date, approved by an active user), and that the AI would add cost but no certainty. I kept them in code.
* **No MCP server** for one agent and one database. The tools are plain read-only functions, so wrapping them in MCP later is a small job.
* **Include the channel in the duplicate hash,** so a supplier can't make its document look like ERP data.


---

[← Documentation index](../README.md) · [Project README](../../README.md)
