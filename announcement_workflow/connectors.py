"""Mock connector + bounded retries.

`MockAnnouncementPublisher` stands in for a real channel (email, Slack, CMS).
It only ever writes a JSON file into a local outbox folder - it never opens a
network connection, so "no real external action occurs" holds by construction.

Failures can be injected (see the `simulate` block in schema.py) so retry and
recovery behaviour can be demonstrated and tested.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable


class TransientConnectorError(Exception):
    """Temporary failure (think HTTP 503 / timeout). Safe to retry."""


class PermanentConnectorError(Exception):
    """Non-retryable failure (think HTTP 400 / 403). Retrying cannot help."""


class RetriesExhausted(Exception):
    def __init__(self, attempts: int, last_error: Exception):
        super().__init__(f"gave up after {attempts} attempt(s): {last_error}")
        self.attempts = attempts
        self.last_error = last_error


class MockAnnouncementPublisher:
    def __init__(self, outbox_dir: Path):
        self.outbox_dir = Path(outbox_dir)
        self.outbox_dir.mkdir(parents=True, exist_ok=True)

    def publish(
        self,
        event_id: str,
        announcement: dict[str, Any],
        attempt: int,
        failures_to_inject: int = 0,
        permanent_failure: bool = False,
    ) -> dict[str, str]:
        if permanent_failure:
            raise PermanentConnectorError("mock 403: channel rejected the message")
        if attempt <= failures_to_inject:
            raise TransientConnectorError(f"mock 503: service unavailable (attempt {attempt})")

        message_id = f"mock-msg-{event_id}"
        target = self.outbox_dir / f"{event_id}.json"
        tmp = target.with_suffix(".tmp")
        # Keyed by event_id => publishing twice overwrites, never duplicates.
        tmp.write_text(
            json.dumps({"message_id": message_id, "event_id": event_id, **announcement}, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, target)
        return {"message_id": message_id, "outbox_file": str(target)}


def call_with_retries(
    fn: Callable[[int], Any],
    max_attempts: int = 3,
    base_delay: float = 0.5,
    max_delay: float = 4.0,
    sleep: Callable[[float], None] = time.sleep,
    on_failure: Callable[[int, Exception, float | None], None] | None = None,
) -> tuple[Any, int]:
    """Call fn(attempt) with exponential backoff.

    * Retries only TransientConnectorError, at most `max_attempts` times in total.
    * PermanentConnectorError is raised straight away (no pointless retries).
    * Returns (result, attempts_used) or raises RetriesExhausted.
    """
    last: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            return fn(attempt), attempt
        except PermanentConnectorError as exc:
            if on_failure:
                on_failure(attempt, exc, None)
            raise RetriesExhausted(attempt, exc) from exc
        except TransientConnectorError as exc:
            last = exc
            delay = min(base_delay * (2 ** (attempt - 1)), max_delay) if attempt < max_attempts else None
            if on_failure:
                on_failure(attempt, exc, delay)
            if delay is not None:
                sleep(delay)
    assert last is not None
    raise RetriesExhausted(max_attempts, last)
