"""Node 2 - VALIDATE: input schema and business rules.

Input event (JSON):

    {
      "event_id": "evt-1001",                 required, 3-64 chars [A-Za-z0-9_-]
      "source": "mock-webhook",               optional
      "received_at": "2026-12-12T09:00:00Z",  optional
      "payload": {
        "title": "...",                       required, 5-120 chars
        "audience": "All Staff",              required, one of ALLOWED_AUDIENCES
        "status": "approved",                 required, must equal "approved"
        "approved_by": "Priya Nair",          required
        "notes": ["...", "..."],              required, 1-10 items, 3-300 chars each
        "effective_date": "2026-12-20",       optional, ISO date
        "contact": "ops@example.test"         optional, e-mail address
      },
      "simulate": {                           optional, TEST ONLY (mock connector)
        "publisher_failures": 2,              fail the first N publish attempts
        "permanent_failure": false            fail with a non-retryable error
      }
    }

All problems are collected (not just the first) so a reviewer sees everything
wrong with an event in one pass.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .redact import contains_secret

ALLOWED_AUDIENCES = ("All Staff", "Engineering", "Sales", "Operations", "Customers")
EVENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,64}$")
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

MAX_NOTES = 10


@dataclass
class ValidationResult:
    ok: bool
    errors: list[dict[str, str]] = field(default_factory=list)
    event: dict[str, Any] | None = None  # normalised event when ok


def _clean(text: str) -> str:
    """Remove control characters and collapse whitespace."""
    return re.sub(r"\s+", " ", _CONTROL_RE.sub("", text)).strip()


def validate_event(raw: Any) -> ValidationResult:
    errors: list[dict[str, str]] = []

    def err(field_name: str, code: str, message: str) -> None:
        errors.append({"field": field_name, "code": code, "message": message})

    if not isinstance(raw, dict):
        err("$", "NOT_AN_OBJECT", "event must be a JSON object")
        return ValidationResult(False, errors)

    # ---- envelope -------------------------------------------------------
    event_id = raw.get("event_id")
    if not isinstance(event_id, str) or not EVENT_ID_RE.match(event_id):
        err("event_id", "INVALID_EVENT_ID", "event_id must be 3-64 chars of letters, digits, '_' or '-'")
        event_id = None

    payload = raw.get("payload")
    if not isinstance(payload, dict):
        err("payload", "MISSING_PAYLOAD", "payload must be an object")
        return ValidationResult(False, errors)

    # ---- payload fields ---------------------------------------------------
    title = payload.get("title")
    if not isinstance(title, str) or not (5 <= len(_clean(title)) <= 120):
        err("payload.title", "INVALID_TITLE", "title is required and must be 5-120 characters")
        title = None
    else:
        title = _clean(title)

    audience = payload.get("audience")
    if audience not in ALLOWED_AUDIENCES:
        err("payload.audience", "INVALID_AUDIENCE", f"audience must be one of {list(ALLOWED_AUDIENCES)}")

    status = payload.get("status")
    if status != "approved":
        err("payload.status", "NOT_APPROVED", "notes must have status 'approved' before an announcement is drafted")

    approved_by = payload.get("approved_by")
    if not isinstance(approved_by, str) or not _clean(approved_by):
        err("payload.approved_by", "MISSING_APPROVER", "approved_by is required")
        approved_by = None
    else:
        approved_by = _clean(approved_by)

    notes = payload.get("notes")
    clean_notes: list[str] = []
    if not isinstance(notes, list) or not (1 <= len(notes) <= MAX_NOTES):
        err("payload.notes", "INVALID_NOTES", f"notes must be a list of 1-{MAX_NOTES} strings")
    else:
        for i, note in enumerate(notes):
            if not isinstance(note, str) or not (3 <= len(_clean(note)) <= 300):
                err(f"payload.notes[{i}]", "INVALID_NOTE", "each note must be a string of 3-300 characters")
            else:
                clean_notes.append(_clean(note))

    effective_date = payload.get("effective_date")
    if effective_date is not None:
        try:
            effective_date = date.fromisoformat(str(effective_date)).isoformat()
        except ValueError:
            err("payload.effective_date", "INVALID_DATE", "effective_date must be an ISO date (YYYY-MM-DD)")
            effective_date = None

    contact = payload.get("contact")
    if contact is not None and (not isinstance(contact, str) or not EMAIL_RE.match(contact.strip())):
        err("payload.contact", "INVALID_CONTACT", "contact must be an e-mail address")
        contact = None
    elif isinstance(contact, str):
        contact = contact.strip()

    # ---- safety: never publish something that looks like a credential ----
    texts = [title or "", contact or ""] + clean_notes
    if any(contains_secret(t) for t in texts):
        err("payload", "SECRET_DETECTED", "content looks like it contains a credential; refusing to draft")

    # ---- simulate block (test-only) ----------------------------------------
    simulate = raw.get("simulate", {})
    sim_clean: dict[str, Any] = {}
    if not isinstance(simulate, dict):
        err("simulate", "INVALID_SIMULATE", "simulate must be an object")
    else:
        failures = simulate.get("publisher_failures", 0)
        if not isinstance(failures, int) or isinstance(failures, bool) or not (0 <= failures <= 10):
            err("simulate.publisher_failures", "INVALID_SIMULATE", "publisher_failures must be an integer 0-10")
        else:
            sim_clean["publisher_failures"] = failures
        perm = simulate.get("permanent_failure", False)
        if not isinstance(perm, bool):
            err("simulate.permanent_failure", "INVALID_SIMULATE", "permanent_failure must be true or false")
        else:
            sim_clean["permanent_failure"] = perm

    if errors:
        return ValidationResult(False, errors)

    normalised = {
        "event_id": event_id,
        "source": str(raw.get("source", "unknown"))[:64],
        "received_at": str(raw.get("received_at", ""))[:40],
        "payload": {
            "title": title,
            "audience": audience,
            "status": status,
            "approved_by": approved_by,
            "notes": clean_notes,
            "effective_date": effective_date,
            "contact": contact,
        },
        "simulate": sim_clean,
    }
    return ValidationResult(True, [], normalised)
