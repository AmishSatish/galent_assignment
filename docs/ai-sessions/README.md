# AI coding sessions (raw, redacted)

Every AI coding session for this project, in order, as the raw files Claude Code wrote, with dead ends included. Only secrets and personal data were removed, plus one attached sample deck (explained in [REDACTIONS.md](REDACTIONS.md)). Every removal is marked in place.

## Files, in order

| # | File | When (UTC) | What happened |
|---|---|---|---|
| 0 | *not available* (see below) | before 19 Dec 2026 | Discovery, with another AI agent on a different computer: understanding the invoice exception process and the ERP schema |
| 1 | [`01-setup-postgres.jsonl`](01-setup-postgres.jsonl) | 19 Dec 2026, 06:56–07:06 | Docker Compose for PostgreSQL and `.env` handling. It ends when I revoke an API key that had been exposed |
| 2 | [`02-build.jsonl.gz`](02-build.jsonl.gz) (gzip) | 19 Dec 07:15 → 21 Dec 2026 | The whole build: brief and client answers, the ingestion pipeline and guardrails, screens, matching and the exception agent, the eval dataset, docs, the CFO deck, design notes and decision log |
| 2a | [`02-build-subagent-calls.jsonl`](02-build-subagent-calls.jsonl) | during session 2 | The 32 compaction calls: the prompts and replies that wrote the summaries for session 2 |
| 2b | [`02-build-tool-output.txt`](02-build-tool-output.txt) | during session 2 | A long tool output that Claude Code saved to a separate file |
| – | [`agent-instructions/`](agent-instructions/) | written during session 2 | The agent's persistent instruction files (its "memory"): plan before building, I make the commits, project context. There was no `CLAUDE.md` |

Session 2 is long, so Claude Code compacted it several times. The compaction summaries appear inside the file as ordinary user turns.

**Session 0 is missing.** Before building, I had a discovery conversation with another AI agent on a different computer. We worked through the invoice exception process and the ERP schema, so that nothing in the brief was missed. That tool would not let me export the conversation, so it can't be included here. What came out of it (the brief, the client's answers, and my understanding of the process and schema) is pasted at the start of session 2.

**Session 2 includes a sample deck for styling.** For the CFO slides, I attached a slide deck from an unrelated project as styling guidance for the new deck. It is outside this project's scope, so its content was removed from the file and a marker left in its place ([REDACTIONS.md](REDACTIONS.md)). The conversation about it is kept.

**Original file names.** Claude Code names session files by session ID. The numbered names above map to the originals as follows:

| Here | Original |
|---|---|
| `01-setup-postgres.jsonl` | `4c53fb0e-77f0-429f-bd66-a6028c0a58dd.jsonl` |
| `02-build.jsonl.gz` | `cec4801e-efee-4f8a-9168-9dd2afc18f59.jsonl` |
| `02-build-subagent-calls.jsonl`, `02-build-tool-output.txt` | files from the `cec4801e-…/` folder that Claude Code keeps beside that session |

## How to read them

Each line is one JSON event: a user message, an assistant message (text, thinking or a tool call), a tool result, or bookkeeping. To list just the conversation:

```bash
zcat 02-build.jsonl.gz | jq -r 'select(.type=="user" or .type=="assistant")
  | [.timestamp, .type, (.message.content | if type=="string" then . else (map(.text? // empty) | join(" ")) end)]
  | @tsv' | less
```

Notes:

* **Images are kept.** About half of session 2 is base64 images: my screenshots of the app, and slide or page previews the agent rendered to check its own work.
* **Line 12,568 of session 2 is a block of NUL bytes**, a glitch already present in the original file Claude Code wrote. It holds no data and was left as is.
* **Session 2 ends on 21 Dec 2026**, when these session records were finalised. Nothing after that point is included.

---

[← Documentation index](../README.md) · [Project README](../../README.md)
