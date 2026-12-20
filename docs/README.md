# Documentation

Setup is covered in the [project README](../README.md). These pages explain how the service works.

| Page | Read it for |
|---|---|
| [Architecture and design](architecture.md) | The problem, the client's rules and where each is enforced, the system diagram, design decisions, security and known limits, repository layout |
| [Intake pipelines](pipelines.md) | How a document is received and processed: the worker, the ERP channel, the external channel, both guardrail layers, record statuses |
| [Matching, the agent and approval](matching-and-approval.md) | The 3-way match checks, when the agent runs, which actions it may propose, how code validates it, emails as evidence, human approval and invoice states |
| [Screens](screens.md) | Each screen in detail (Activity, ERP intake, External intake, Review queue, invoice case) and the design language behind them |
| [API reference](api.md) | Every endpoint: method, path, body, response, errors, with curl examples |
| [Data model](data-model.md) | The ER diagram and every table and column group |
| [Document formats](document-formats.md) | What each channel accepts: value formats, invoices, emails and every ERP document type |
| [Prompts, evaluation, tests and configuration](prompts-eval-tests.md) | Prompt versioning and models, the 39-case evaluation dataset, the test suites, every `.env` setting |

**Suggested reading order:**

* **Reviewers:** architecture → pipelines → matching and approval.
* **Using the app:** screens.
* **Integrating with it:** API reference and document formats.
