# Documentation

Setup is covered in the [project README](../README.md). The documentation is in three folders:

```
docs/
  submission/     the documents the brief asks for: design notes, decision log, CFO deck
  reference/      how the service works, page by page
  ai-sessions/    the raw AI coding sessions, redacted, and the agent's instruction files
```

## Submission documents

| Document | What it is |
|---|---|
| [Design notes](submission/design-notes.md) ([PDF, two pages](submission/design-notes.pdf)) | Architecture, assumptions, trade-offs, security, measured cost per case, edge cases covered and skipped, scaling to 40,000 invoices a month |
| [Decision log](submission/decision-log.md) ([PDF, one page](submission/decision-log.pdf)) | How I worked with the AI coding agent: where it was wrong, what I overruled and why |
| CFO deck ([PowerPoint](submission/cfo-deck/orvane-cfo-deck.pptx), [PDF](submission/cfo-deck/orvane-cfo-deck.pdf)) | The value case for Orvane's CFO and the ask: a 6-week shadow pilot |
| [AI sessions](ai-sessions/README.md) | Every AI coding session as a raw file, in order, with secrets and personal data redacted and marked |

## Reference

| Page | Read it for |
|---|---|
| [Architecture and design](reference/architecture.md) | The problem, the client's rules and where each is enforced, the system diagram, design decisions, security and known limits, repository layout |
| [Intake pipelines](reference/pipelines.md) | How a document is received and processed: the worker, the ERP channel, the external channel, both guardrail layers, record statuses |
| [Matching, the agent and approval](reference/matching-and-approval.md) | The 3-way match checks, when the agent runs, which actions it may propose, how code validates it, emails as evidence, human approval and invoice states |
| [Screens](reference/screens.md) | Each screen in detail (Activity, ERP intake, External intake, Review queue, invoice case) and the design language behind them |
| [API reference](reference/api.md) | Every endpoint: method, path, body, response, errors, with curl examples |
| [Data model](reference/data-model.md) | The ER diagram and every table and column group |
| [Document formats](reference/document-formats.md) | What each channel accepts: value formats, invoices, emails and every ERP document type |
| [Prompts, evaluation, tests and configuration](reference/prompts-eval-tests.md) | Prompt versioning and models, the 39-case evaluation dataset, the test suites, every `.env` setting |

**Suggested reading order:**

* **Reviewers:** design notes → architecture → pipelines → matching and approval → decision log.
* **Using the app:** screens.
* **Integrating with it:** API reference and document formats.
