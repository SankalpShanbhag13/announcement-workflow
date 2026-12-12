# Implementation Notes - AUTO-037 AI Automations: Announcement Draft Workflow

## 1. Goal
Convert **approved notes** into a **formatted announcement** for an independent fictional client, in a
simulated environment. Mandatory: explicit trigger, validation, transformation/decision, logged output,
mock connectors, bounded retries, and human approval before any external action.

## 2. Approach and tools
I used the **Python variant** that the assignment explicitly allows ("use Python instead of n8n; preserve
decision logic and output"). Reasons: version-controlled, easy to test, runs anywhere with zero setup.

* **Tools:** Python 3 standard library only (`json`, `http.server`, `argparse`, `unittest`), Git.
* **Mock webhook / JSON:** events are JSON files, or POSTed to a local `127.0.0.1` endpoint.
* **Mock connector:** writes a JSON file to `outbox/`. It never opens a socket.
* **AI assistance:** I used an AI assistant to help write and review the code. I reviewed every module,
  ran the tests and demo myself, and can explain each design decision below.

## 3. Workflow (Day 1 mapping: trigger, input schema, nodes, expected output)

| # | Node | Module | What it does |
|---|---|---|---|
| 1 | Trigger | `workflow.run`, `cli.py`, `webhook_server.py` | File, manual CLI or mock webhook starts a run; raw event logged (redacted) |
| 2 | Validate | `schema.py` | Required fields, types, lengths, allowed audience, ISO date, e-mail, `status == "approved"`, approver present, secret scan. **All** errors are returned together |
| 3 | Dedupe | `state.py` | Idempotency on `event_id` plus a content hash |
| 4 | Transform | `transform.py` | Cleans notes (whitespace, control chars, capitalisation, full stops) and renders subject, Markdown body and plain-text body |
| 5 | Human approval | `approval.py` | Draft is shown to a person; nothing is sent until they approve. Can be inline, interactive, or parked as `PENDING_APPROVAL` and resolved later |
| 6 | Publish | `connectors.py` | Mock connector with bounded exponential-backoff retries and a dead-letter queue |
| 7 | Log | `logger.py`, `redact.py` | JSON-lines record per step; secrets redacted before writing |

**Input schema:** see the docstring at the top of `schema.py` (also reproduced in `events/*.json`).

**Expected output (normal event):** subject `[Announcement] <title>`, then a Markdown body with title,
audience and effective date, a greeting, one bullet per note, a contact line and an "Approved by" line.
It is written to `outbox/<event_id>.json`; the draft is also saved as `drafts/<event_id>.md`.

## 4. Key design decisions

1. **Two separate approvals.** The *notes* arrive already approved (validated as `status == "approved"` with
   a named approver). The *drafted announcement* still needs a human decision before anything leaves the
   system. Validation never counts as approval of the final message.
2. **Safe rejection, not crashing.** Garbage input (`null`, a list, a string, missing fields) yields a
   clean `REJECTED_INVALID` result with a list of errors. Invalid events are logged but never stored or sent.
3. **Bounded retries.** At most 3 attempts, backoff 0.5s -> 1s (capped at 4s). Only *transient* errors are
   retried; a *permanent* error (mock 403) fails immediately because retrying cannot help.
4. **Dead-letter + replay.** After the last failed attempt the draft is saved to `dead_letter/` and the event
   is marked `FAILED`. `replay` re-publishes it once the connector is healthy, re-using the earlier human
   approval, and removes the dead-letter file on success.
5. **Idempotency (how repeated events are handled).**
   * same `event_id` and same content, already `PUBLISHED` or `PENDING_APPROVAL` -> `DUPLICATE_IGNORED`,
     no second message, original `message_id` returned;
   * same `event_id` but *different* content -> `CONFLICT_REJECTED` (protects against silent overwrites);
   * previously `DECLINED` or `FAILED` -> may be processed again;
   * the connector is also keyed by `event_id`, so even a double send cannot create two outbox files.
6. **Secrets.** A note that looks like a credential (API key, bearer token, `password=...`, long base64 blob)
   is rejected with `SECRET_DETECTED`, and all log data is redacted regardless. Sensitive dictionary keys
   (`api_key`, `password`, `token`, `authorization`...) are always masked.
7. **No real external action - enforced, not just promised.** The only side effect is writing inside the
   working directory. A test patches `socket` so any network attempt raises, then runs every scenario.

## 5. Acceptance checks -> evidence

| Acceptance check | How it is met | Test |
|---|---|---|
| Normal event produces the specified result | `01_normal.json` -> formatted announcement in outbox | `TestNormal` |
| Invalid event rejected or routed safely | `02_invalid.json`, garbage inputs, unapproved notes, secrets | `TestInvalid` |
| Simulated failure is logged | WARN per failed attempt, ERROR on exhaustion; recovery shown | `TestFailureAndRecovery` |
| No real external action occurs | network disabled during tests; output is a local file only | `TestNoExternalAction` |
| Repeated events handled as documented | section 4.5 above | `TestDuplicates` |
| Human approval before external action | outbox empty until approval; decline sends nothing | `TestApprovalGate` |
| Secrets redacted | secrets absent from `workflow.jsonl` | `TestSecretsAndLogs` |

Run everything with `python3 -m unittest discover -s tests -v` (24 tests, all passing) or watch the
scenarios with `python3 -m announcement_workflow demo`.

## 6. Three-day plan - how it maps

* **Day 1:** trigger, input schema, node map and expected output defined (sections 3 and `docs/workflow_definition.json`);
  three required synthetic events (normal, invalid, failure) plus two extras.
* **Day 2:** workflow and error branches implemented; normal and invalid events run against the mock services.
* **Day 3:** failure/recovery test, log inspection, secret redaction, workflow export and these setup notes.

## 7. Setup
```bash
git clone <repo-url> && cd announcement-workflow     # Python 3.10+; no dependencies
python3 -m announcement_workflow demo
python3 -m unittest discover -s tests -v
```

## 8. Limitations and possible extensions
* The announcement is built from a fixed template. An LLM could draft the wording at node 4; the validation,
  secret scan and approval gate would stay in place and become *more* important.
* State is a single JSON file, which is fine for a prototype; a real deployment would use a database with locking.
* Approvals are identified by a reviewer name only; production would add authentication.
* The mock connector could be swapped for a real one (email/Slack) behind the same `publish()` interface,
  but only after the approval gate and credentials handling are reviewed.
