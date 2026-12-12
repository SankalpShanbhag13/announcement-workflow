# Announcement Draft Workflow (AUTO-037)

A standalone, fully local prototype that converts **approved notes into a formatted announcement**.
It has an explicit trigger, validation, transformation, a human approval gate, a mock connector with
bounded retries, and structured, redacted logs. Python 3.10+ and the standard library only.
No real company integration, no network calls, synthetic data only.

```
trigger -> validate -> dedupe -> transform -> HUMAN APPROVAL -> publish (mock, bounded retries) -> log
              |           |                        |                    |
        REJECTED_INVALID  DUPLICATE_IGNORED   DECLINED_BY_HUMAN   FAILED_DEAD_LETTERED (replayable)
```

## Quick start

```bash
python3 -m announcement_workflow demo                  # runs all 8 scenarios in a clean ./runtime folder
python3 -m unittest discover -s tests -v               # 24 tests
```

## Using it

```bash
# 1. Trigger from a file. Default decision is "pending" - the draft is parked, nothing is sent.
python3 -m announcement_workflow run events/01_normal.json

# 2. A human approves (or rejects) the parked draft.
python3 -m announcement_workflow approve evt-1001 --decision approve --reviewer "Priya Nair"

# Or decide in one step / interactively
python3 -m announcement_workflow run events/01_normal.json --decision approve
python3 -m announcement_workflow run events/01_normal.json --decision prompt

# Re-publish approved events that hit the dead-letter queue (once the connector is healthy)
python3 -m announcement_workflow replay
```

### Mock webhook (local test endpoint)

```bash
python3 -m announcement_workflow serve --port 8080       # binds to 127.0.0.1 only
curl -X POST localhost:8080/webhook -d @events/01_normal.json            # -> 202 PENDING_APPROVAL
curl -X POST localhost:8080/approve/evt-1001 \
     -d '{"decision":"approve","reviewer":"Priya Nair"}'                 # -> PUBLISHED
curl localhost:8080/status/evt-1001
```

## Where things go (all inside `--workdir`, default `./runtime`)

| Path | Contents |
|---|---|
| `logs/workflow.jsonl` | one redacted JSON record per workflow step |
| `drafts/<event_id>.md` | the drafted announcement awaiting / after approval |
| `outbox/<event_id>.json` | the mock "sent" message (this is the only external effect) |
| `dead_letter/<event_id>.json` | drafts whose publish failed after all retries |
| `state/state.json` | idempotency + pending-approval state |

## Synthetic test events (`events/`)

| File | Purpose | Expected result |
|---|---|---|
| `01_normal.json` | happy path | `PUBLISHED` |
| `02_invalid.json` | 7 different validation errors | `REJECTED_INVALID` |
| `03_transient_failure.json` | publisher fails twice | `PUBLISHED` on attempt 3 |
| `04_exhausted_failure.json` | publisher fails 5 times | `FAILED_DEAD_LETTERED`, then `replay` -> `PUBLISHED` |
| `05_secret_in_notes.json` | fake API key inside a note | `REJECTED_INVALID` (`SECRET_DETECTED`), key never logged |

Sending `01_normal.json` twice demonstrates duplicate handling (`DUPLICATE_IGNORED`).
The optional `simulate` block in an event is a **test-only** hook that makes the mock connector fail.

## Layout

```
announcement_workflow/  redact.py  logger.py  schema.py  transform.py  connectors.py
                        approval.py  state.py  workflow.py  cli.py  webhook_server.py
events/                 synthetic test events
tests/                  24 unit/acceptance tests
docs/                   IMPLEMENTATION_NOTES.md, workflow_definition.json
```

See `docs/IMPLEMENTATION_NOTES.md` for design decisions and the acceptance-check mapping.
