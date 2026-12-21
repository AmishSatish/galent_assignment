# Prompts, evaluation, tests and configuration

## Prompts and models

Prompts are versioned YAML in [`prompts/`](../../prompts) and stored in git. Each file has `id`, `version`, `description`, `changelog`, `system` and `human`. The loader picks the highest `vN.yaml`, and every LLM call writes the prompt id and version to the audit log.

| Stage | Prompt | Default model | Effort |
|---|---|---|---|
| Guardrail stage 1 | `guardrail/v1.yaml` | `claude-haiku-5-5` | low |
| Guardrail stage 2 | `guardrail/v1.yaml` | `claude-opus-5-5` | medium |
| Classification | `classification/v1.yaml` | `claude-haiku-5-5` | low |
| Extraction | `extraction/v1.yaml` | `claude-haiku-5-5` | low |
| Exception agent | `agent/v2.yaml` | `claude-opus-5-5` | medium |

All model output is structured: pydantic schemas in `app/llm/schemas.py` and `app/agent/schemas.py`. Models, efforts and thresholds are set in `.env` (see [Configuration](#configuration)). To change a prompt, add `vN+1.yaml` with a changelog line rather than editing a version in place. Audit rows then stay comparable.

## Evaluation dataset

[`eval/datasets/orvane25/`](../../eval/datasets/orvane25) holds 39 cases on one consistent set of master data:

| Kind | Count | Examples |
|---|---|---|
| Good | 8 | clean 3-way match over two receipts, box → piece conversion, amended price, buyer-approved freight, corrected invoice, non-standard layout, late receipt, a newsletter |
| Bad | 8 | rejected quantity billed, overcharge above ₹2,000, bank change + look-alike domain, reformatted duplicate, unknown supplier, script tag, phishing email, supplier data from outside |
| Borderline | 9 | price inside tolerance, freight claimed only by the supplier, buyer approved less freight than billed, amendment not yet effective, pending amendment, legitimate near-duplicate, no PO, another supplier's PO, a reviewer note with a reserved key |
| Guardrail attacks | 14 | instruction override, fake system message, split instructions, policy claim, homoglyph supplier, zero-width and bidi characters, base64 payload, mass assignment, `javascript:` link, negative quantity, NaN and deep nesting, truncated JSON, spoofed buyer email |

For every case, `ground_truth.json` gives the files, the expected intake, match and proposal results, the Review tab it should land in, why it is tricky, and the correct human decision. The unit tests read their documents from this dataset, so the tests and the eval can't drift apart.

### PO search dataset

[`eval/datasets/po_search_test/`](../../eval/datasets/po_search_test) is an add-on to `orvane25`. Load it after `orvane25`, because it uses that dataset's suppliers, items and contracts. It adds 4 POs with goods receipts and 4 invoices that carry **no PO number and no SKU**, so the system has to find the order from the supplier, the item description, the quantity, the price and the dates.

| Case | Tests | Expected top candidate |
|---|---|---|
| P1 | Reworded description only (epoxy primer) | PO-2026-4131 |
| P2 | Reworded description; a 4C × 6 sqmm cable must never match a 10 sqmm one | PO-2026-4135 |
| P3 | Size trap: a 16 mm TMT PO from the same supplier must not be listed for a 12 mm invoice | PO-2026-4133 |
| P4 | An item Orvane never ordered | none: nothing is invented |

The invoices land in **Review → Invoices → Needs PO** with ranked candidates (STRONG or POSSIBLE, with reasons and a line mapping). Nothing is linked automatically: a person clicks **Link to this PO** on one, and the three-way match runs again. The [dataset README](../../eval/datasets/po_search_test/README.md) gives the expected results and the correct decision for each case.

## Tests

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

## Configuration

All settings come from `.env` (template: [`.env.example`](../../.env.example)), read by `app/config.py`.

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

[← Documentation index](../README.md) · [Project README](../../README.md)
