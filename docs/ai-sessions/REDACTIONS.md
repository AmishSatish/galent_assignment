# Redactions

Only secrets and personal data were removed from the session files. Every removal is replaced in place by a marker, so you can see where it was and what kind of value it held. Nothing else was edited: no turns were deleted, reordered or reworded.

## Markers

| Marker | What was there |
|---|---|
| `[REDACTED:anthropic-api-key]` | An Anthropic API key |
| `[REDACTED:db-password]` | The local PostgreSQL password, in `.env` lines, commands or connection URLs |
| `[REDACTED:secret]` | Any other value assigned to a `…PASSWORD`, `…SECRET`, `…TOKEN` or `…API_KEY` setting |
| `[REDACTED:personal-email]` | My personal email address, including partly masked forms |
| `/home/[REDACTED:username]` and `-home-[REDACTED:username]-` | My operating-system username in file paths |
| `[REMOVED: third-party sample deck attached as style reference]` | A slide deck (as a PDF) that I attached as styling guidance for the new CFO deck. See the note below |

**The one exception.** The sample deck is neither a secret nor personal data, so removing it goes beyond the two categories in the brief. It came from an unrelated project and is outside this project's scope, so I took it out rather than publish it. The conversation around it is unchanged, so the sequence of events stays complete: I attached a deck for styling guidance, and the agent used it to style the CFO slides.

**Kept on purpose:** my name, as the author of the submission; placeholder values such as `${POSTGRES_PASSWORD}` or `change-me-…`; the synthetic Orvane data; and all screenshots.

## Counts

| File | API key | DB password | Other secret | Personal email | Username in paths | Third-party PDF |
|---|---|---|---|---|---|---|
| `01-setup-postgres.jsonl` | 2 | 71 | 4 | 3 | 88 | – |
| `02-build.jsonl.gz` | – | 353 | 22 | 61 | 33,456 | 2 (the same PDF, stored twice in the raw format) |
| `02-build-subagent-calls.jsonl` | – | – | – | – | 32 | – |
| `02-build-tool-output.txt` and `agent-instructions/` | – | – | – | – | – | – |

## How it was done and checked

* Secret values were read from the local `.env` by the redaction script itself and replaced wherever they occurred, in plain or JSON-escaped form. They were never printed or shown to the agent. Pattern rules then caught keys, passwords in settings and URLs, email addresses and paths.
* After redaction, each file was re-scanned. Zero of the original secret values remain, and there are no `sk-ant-` keys (other than documentation placeholders such as `sk-ant-admi…`), no personal email addresses, no `/home/<user>` paths and no embedded PDFs. Every line still parses as JSON, except the NUL-byte line noted in the [README](README.md).
* The API key that appears in session 1 was revoked during that session, before any of this was published.
* The redaction script was a temporary tool and is not part of the repository.
