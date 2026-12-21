---
name: orvane-project-context
description: "Background on the FDE assessment - an invoice exception agent for a fictional customer, Orvane Industrial, with a 10-hour cap"
metadata:
  node_type: memory
  type: project
  originSessionId: cec4801e-efee-4f8a-9168-9dd2afc18f59
  modified: 2026-12-20T13:35:32.775Z
---

This is an FDE assessment: build an invoice exception agent for the fictional Orvane Industrial. The time limit is 10 hours, and the submission is due within five days of the brief.

**Deliverables:**
- a git repository and a README that runs in 15 minutes
- a live link, or a container setup plus an infrastructure plan
- a two-page design note
- the raw AI session files
- a one-page decision log about working with the AI
- at most five CFO slides
- an evaluation of 20 or more cases

**Client rules:**
- Price tolerance is 2% or ₹2,000 per invoice, whichever is lower.
- Quantity has no tolerance.
- Freight must be on the PO or approved by the buyer in writing.
- Only the supplier master team can change bank details, after calling a contact on file.
- A person approves every change to money, invoices, POs or supplier data.
- Audit records are kept for 7 years.

**Stack:** FastAPI and PostgreSQL 16 in Docker Compose (Docker Desktop on WSL2). The 26-table schema is in db/init.sql. The user wants LangChain for the ingestion pipeline and prompts kept in their own folder.

**Phase 1 (planned 2026-12-19):** JSON intake page and API, content-hash dedupe, guardrail, classification, then insert into the DB.

**UI decision (2026-12-19):** the app screens stay as Jinja2 plus plain JavaScript, with a hand-written design system, no build step and no CDN. They are Overview, ERP intake, External intake, Activity and Review queue.

**Synthetic data generator (approved 2026-12-19):** a separate tool in `tools/datagen/` that never runs as part of the service.
- It has its own requirements, LangChain chain and prompts. It runs under a docker-compose `tools` profile with a Streamlit screen, and also has a command line.
- The unit of generation is a case: one purchase from contract → PO → GR → invoice, plus any emails. Code plans the numbers and the labels. The LLM only adds realistic text. Code then checks that every planned value survived the LLM step.
- ERP data is always valid. A bad-data slider (default 25%) applies to external data. The bad share is split by weight: business exceptions 50%, fraud 30%, guardrail 20%. The good share includes tricky-but-correct cases.
- An "ERP change events" option is off by default. Labels cover Phase 1 now and provisional Phase 2 outcomes.
- It writes to `eval/datasets/<name>/`, can send datasets to the app through the intake API, and scores the app's results against the labels.

**Phase 2 decisions (2026-12-20):**
- Code does every deterministic check, including the 3-way match (PO/GR/invoice), unit conversion and the 2%/₹2,000 tolerance.
- A clean 3-way match never pays automatically. It is shown as strong evidence for approval, and a person approves or rejects it, as the client asked.
- The AI runs only on mismatches. It uses read-only tools and returns structured JSON. Code then validates that output, and the case goes to the Review queue.
- No MCP server: in-process read-only tools.
- No separate agent screen: results show on Activity and in the Review queue.
- Approver actions: Approve, Reject, Send email, Route to, Hold, Ask the agent again.
- Email is simple: it is stored as an outbound record and shown on the case. There is no SMTP and no Mailpit.
- The approver is the name typed in the top-right chip. There are no roles or logins (`approvals.approver_name`).
- A price rise explained by an approved contract amendment is settled by code, without the AI.
- The agent is off by default (`AGENT_ENABLED=false`), to save API credit until the user approves a costed live run.

Related: [[plan-before-build]]
