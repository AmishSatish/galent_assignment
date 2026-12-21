# Orvane invoice exception agent

An accounts-payable service for **Orvane Industrial**, a fictional Indian manufacturer. It checks every supplier invoice against the purchase order, goods receipts and contract, works out why the ones that don't match are wrong, and makes sure a person approves every payment.

> All data in this repository is synthetic. Company names, people, tax IDs and bank accounts are invented. Email domains use the reserved `.example` TLD.

## The problem

Orvane's AP team matches each invoice against three documents:

* the **PO**: what was ordered, at what price
* the **goods receipt**: what actually arrived
* the **contract**: the agreed price, possibly amended

Most invoices match. The rest take most of the team's time, and each has a different cause: a partial delivery, boxes billed against pieces, an amended price, freight a buyer approved by email, a corrected invoice, a duplicate with its number written differently. The inbox also receives fraud (bank-change requests from look-alike domains) and documents that try to give instructions to an AI.

The client's rules:

* price tolerance of **2% or ₹2,000, whichever is lower**
* **no quantity tolerance**
* freight only if **on the PO or approved by the buyer in writing**
* bank details changed **only by the supplier master team**
* **a person approves every change** to money or supplier data
* audit kept for **7 years**

## What this project does

* **Two intake channels.**
  * A strict, trusted **ERP channel** for master data, contracts, POs and receipts.
  * An untrusted **external channel** for invoices, emails and anything else. Every external document is screened by code and then by an LLM guardrail (Claude Haiku, escalating to Opus) before anything is stored.
* **Code does every check that has a right answer:** 3-way match in base units, arithmetic, price tolerance, freight, supplier master data, duplicates. A clean match never touches a model.
* **An AI agent investigates only the exceptions,** using read-only tools, and proposes one action with evidence.
* **Code checks the agent's proposal.** The action must be allowed, code computes the amount, cited evidence must exist, and a freight approval must come from the right buyer.
* **A person approves or rejects every proposal.** The approval is bound to a hash of what they saw, and every step is in the audit log.

**Stack:** Python 3.12 · FastAPI · SQLAlchemy (async) · PostgreSQL 16 · Anthropic Claude via LangChain · Jinja + plain JS (no build step) · Docker Compose.

---

## Setup

### 1. Prerequisites

| | Notes |
|---|---|
| **Git** | To clone the repository |
| **Docker + Docker Compose v2** | Docker Desktop on macOS/Windows (on Windows, with the WSL 2 backend), or Docker Engine on Linux |
| **Anthropic API key** (optional) | From console.anthropic.com. Without one, the app runs with no AI calls, and external documents wait in the Review queue. |
| **Free ports** | `8000` (app) and `5432` (Postgres), both bound to `127.0.0.1` only. Change them in `.env`. |

You don't need Python, Node or Postgres installed on your machine. Docker provides them.

### 2. Clone

```bash
git clone https://github.com/AmishSatish/galent_assignment.git
cd galent_assignment
```

### 3. Configure

```bash
cp .env.example .env
```

Edit `.env`:

| Setting | What to put |
|---|---|
| `POSTGRES_USER`, `POSTGRES_PASSWORD` | Any user name and a long random password (e.g. `openssl rand -base64 24`) |
| `ANTHROPIC_API_KEY` | Your key, or leave it empty for a no-AI run |
| `AGENT_ENABLED` | `false` (default): exceptions go straight to a person. `true`: the agent investigates them, using Opus and spending credit. |

`.env` is git-ignored and never baked into the image. Don't commit it.

### 4. Install dependencies and start

```bash
docker compose up -d --build
```

This builds the app image, which installs everything in [`requirements.txt`](requirements.txt) into a Python 3.12 image. It then starts two containers:

* **`db`:** Postgres 16. On first start it creates the schema from `db/init.sql`.
* **`api`:** the FastAPI app and its background workers. On startup it applies `db/migrations/*.sql`.

The first build takes a few minutes, and later starts take seconds.

<details>
<summary>Running the app outside Docker instead (optional)</summary>

```bash
docker compose up -d db                     # Postgres only (creates the schema on first start)
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
# In .env, set DATABASE_URL=postgresql+asyncpg://<user>:<password>@localhost:5432/orvane
uvicorn app.main:app --reload --port 8000
```
</details>

### 5. Check it's running

```bash
docker compose ps                 # db "healthy", api "running"
curl -s localhost:8000/health     # {"status":"ok"}
```

### 6. Open the app

| URL | Screen |
|---|---|
| http://localhost:8000 | **Activity**: everything received, live, with each document's pipeline and audit log |
| http://localhost:8000/review | **Review queue**: invoice cases and everything waiting for a person |
| http://localhost:8000/erp | **ERP intake**: master data, contracts, POs, goods receipts |
| http://localhost:8000/intake | **External data**: invoices, emails, anything from outside |
| http://localhost:8000/docs | **API docs** (Swagger) |

Click your name (top right) to set it first. Every review action is recorded under it.

### 7. Load the test data

The database starts empty. There are two synthetic datasets, and they must be loaded **in this order**, because the second uses the first one's suppliers, items and contracts:

* **A. [`eval/datasets/orvane25`](eval/datasets/orvane25):** the main scenario. 6 suppliers, 30 POs and 39 test cases (good, bad, borderline and guardrail attacks).
* **B. [`eval/datasets/po_search_test`](eval/datasets/po_search_test):** 4 invoices with no PO number and no SKU, to test how the system finds the right purchase order.

Upload each step on the screen shown, and wait on the **Activity** screen for it to finish before starting the next.

**A. Main scenario: [`eval/datasets/orvane25/`](eval/datasets/orvane25)**

| Step | Screen | Files |
|---|---|---|
| 1 | ERP | `erp/01_users.json` … `erp/08_goods_receipts.json`, one at a time, in order |
| 2 | External | all of `external/1_before_invoices/` |
| 3 | External | all of `external/2_invoices/` |
| 4 | ERP | `erp/09_late_goods_receipt.json` |
| 5 | External | all of `external/3_follow_ups/` |
| 6 | ERP | `erp/10_guardrail_case_pos_and_receipts.json` |
| 7 | External | all of `external/4a_guardrail_emails/` |
| 8 | External | all of `external/4b_guardrail_documents/` |

**B. PO search: [`eval/datasets/po_search_test/`](eval/datasets/po_search_test)** (only after A)

| Step | Screen | Files |
|---|---|---|
| 9 | ERP | `erp/01_new_pos_and_receipts.json` (4 POs and 4 goods receipts) |
| 10 | External | all of `external/` (invoices P1–P4) |

Use the file picker on each screen (multi-select works). On Windows with WSL, the repository is at `\\wsl$\<distro>\<path>`. Or use curl:

```bash
# A, step 1 (repeat for each ERP file in order)
curl -s -F "files=@eval/datasets/orvane25/erp/01_users.json" localhost:8000/api/v1/internal/intake/files
# A, step 3 (a whole external folder at once)
curl -s $(printf -- '-F files=@%s ' eval/datasets/orvane25/external/2_invoices/*.json) localhost:8000/api/v1/intake/files
# B, steps 9 and 10
curl -s -F "files=@eval/datasets/po_search_test/erp/01_new_pos_and_receipts.json" localhost:8000/api/v1/internal/intake/files
curl -s $(printf -- '-F files=@%s ' eval/datasets/po_search_test/external/*.json) localhost:8000/api/v1/intake/files
```

**Where to check the results:**

* **A:** the **Review queue** and **Activity** screens. The expected result for each case is in [`ground_truth.json`](eval/datasets/orvane25/ground_truth.json).
* **B:** **Review queue → Invoices → Needs PO.** Each invoice shows ranked PO candidates with their reasons. Nothing is linked automatically: click **Link to this PO** on the right candidate, and the three-way match runs again. P1–P3 should re-match CLEAN. P4 has no candidates and should not be linked. Details are in the [dataset README](eval/datasets/po_search_test/README.md).

> **Cost:** ERP uploads never call a model. Each external document makes one Haiku call, and Opus runs only when something looks wrong. The agent (Opus) runs only on invoices with exceptions, and only with `AGENT_ENABLED=true`. The Activity screen shows the real cost of every call.

### 8. Run the tests

```bash
docker compose exec -T api python -m pytest -q --ignore=tests/live     # unit tests: no network, no model calls
```

### 9. Stop or reset

```bash
docker compose logs -f api     # follow the app logs
docker compose down            # stop (data is kept)
docker compose down -v         # stop and DELETE all data
```

| Problem | Fix |
|---|---|
| `POSTGRES_USER is not set in .env` | Run step 3 |
| Port already in use | Change `API_PORT` / `POSTGRES_PORT` in `.env` |
| External documents wait in **Guardrail** marked *AI unavailable* | Missing or invalid API key, or no credit. Fix it, then **Re-run** from the Review queue. |
| ERP document `FAILED`: *not in the ERP data* | Upload its parent first. The message names the template to use. |
| The API can't connect after changing `POSTGRES_PASSWORD` | The password applies only on first start: `docker compose down -v` (this deletes data) |

---

## Learn more

**See the [`docs/`](docs/README.md) folder** for how everything works: the architecture and design decisions, both intake pipelines and the guardrails, matching and the agent, every screen, every API endpoint, the data model, the document formats, and prompts, evaluation and configuration.
