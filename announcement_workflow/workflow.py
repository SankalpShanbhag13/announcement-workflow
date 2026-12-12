"""The orchestrator. Node order:

  1 TRIGGER   receive event (file / mock webhook / manual)
  2 VALIDATE  schema + business rules + secret check   -> REJECTED_INVALID
  3 DEDUPE    idempotency on event_id + content hash    -> DUPLICATE_IGNORED / CONFLICT
  4 TRANSFORM approved notes -> formatted announcement
  5 APPROVAL  human gate before any external action     -> DECLINED_BY_HUMAN / PENDING_APPROVAL
  6 PUBLISH   mock connector with bounded retries       -> PUBLISHED / FAILED_DEAD_LETTERED
  7 LOG       structured, redacted JSONL on every step
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import state as st
from .approval import Approver, Decision
from .connectors import MockAnnouncementPublisher, RetriesExhausted, call_with_retries
from .logger import StructuredLogger
from .schema import validate_event
from .transform import build_announcement

# Result statuses
PUBLISHED = "PUBLISHED"
REJECTED_INVALID = "REJECTED_INVALID"
DUPLICATE_IGNORED = "DUPLICATE_IGNORED"
CONFLICT = "CONFLICT_REJECTED"
PENDING_APPROVAL = "PENDING_APPROVAL"
DECLINED = "DECLINED_BY_HUMAN"
FAILED = "FAILED_DEAD_LETTERED"
NOT_PENDING = "NOT_PENDING"


@dataclass
class Result:
    status: str
    event_id: str | None
    run_id: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class AnnouncementWorkflow:
    def __init__(
        self,
        workdir: Path | str,
        max_attempts: int = 3,
        base_delay: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
        echo: bool = False,
    ):
        self.workdir = Path(workdir)
        self.max_attempts = max_attempts
        self.base_delay = base_delay
        self.sleep = sleep
        self.echo = echo
        self.store = st.StateStore(self.workdir / "state" / "state.json")
        self.publisher = MockAnnouncementPublisher(self.workdir / "outbox")
        self.log_path = self.workdir / "logs" / "workflow.jsonl"
        self.drafts_dir = self.workdir / "drafts"
        self.dead_letter_dir = self.workdir / "dead_letter"

    # ------------------------------------------------------------------ run
    def run(self, raw_event: Any, approver: Approver | None = None) -> Result:
        run_id = uuid.uuid4().hex[:8]
        log = StructuredLogger(self.log_path, run_id, self.echo)
        hint = raw_event.get("event_id") if isinstance(raw_event, dict) else None
        hint = hint if isinstance(hint, str) else None

        # 1 TRIGGER
        log.log(hint, "trigger", "INFO", "event received", event=raw_event)

        # 2 VALIDATE
        vr = validate_event(raw_event)
        if not vr.ok:
            log.log(hint, "validate", "WARN", "event rejected: invalid", errors=vr.errors)
            res = Result(REJECTED_INVALID, hint, run_id, "event failed validation; nothing drafted or sent",
                         {"errors": vr.errors})
            log.log(hint, "result", "INFO", "run finished", status=res.status)
            return res
        event = vr.event
        eid = event["event_id"]
        log.log(eid, "validate", "INFO", "event valid")

        # 3 DEDUPE / idempotency
        chash = st.content_hash(event)
        existing = self.store.get(eid)
        if existing:
            if existing["content_hash"] != chash:
                log.log(eid, "dedupe", "WARN", "same event_id with different content; rejected")
                res = Result(CONFLICT, eid, run_id,
                             "event_id already used with different content; rejected for safety",
                             {"existing_status": existing["status"]})
                log.log(eid, "result", "INFO", "run finished", status=res.status)
                return res
            if existing["status"] in (st.PUBLISHED, st.PENDING_APPROVAL):
                log.log(eid, "dedupe", "INFO", "duplicate event ignored", existing_status=existing["status"])
                res = Result(DUPLICATE_IGNORED, eid, run_id,
                             f"duplicate of an event already {existing['status']}; no new action taken",
                             {"existing_status": existing["status"], "message_id": existing.get("message_id")})
                log.log(eid, "result", "INFO", "run finished", status=res.status)
                return res
            log.log(eid, "dedupe", "INFO", f"re-processing previously {existing['status']} event")
        else:
            log.log(eid, "dedupe", "INFO", "new event")

        # 4 TRANSFORM
        announcement = build_announcement(event)
        self._save_draft(eid, announcement)
        self.store.put(eid, status=st.PENDING_APPROVAL, content_hash=chash, event=event,
                       announcement=announcement, attempts=0, approval=None)
        log.log(eid, "transform", "INFO", "announcement drafted",
                subject=announcement["subject"], bullets=announcement["bullet_count"])

        # 5 HUMAN APPROVAL GATE
        if approver is None:
            log.log(eid, "approval", "INFO", "draft parked; awaiting human approval")
            res = Result(PENDING_APPROVAL, eid, run_id, "draft ready; waiting for a human decision",
                         {"subject": announcement["subject"]})
            log.log(eid, "result", "INFO", "run finished", status=res.status)
            return res
        decision = approver(eid, announcement)
        return self._apply_decision(eid, decision, log, run_id)

    # --------------------------------------------------------------- decide
    def decide(self, event_id: str, approve: bool, reviewer: str, reason: str = "") -> Result:
        """Resume a parked draft with a human decision."""
        run_id = uuid.uuid4().hex[:8]
        log = StructuredLogger(self.log_path, run_id, self.echo)
        rec = self.store.get(event_id)
        if not rec or rec["status"] != st.PENDING_APPROVAL:
            log.log(event_id, "approval", "WARN", "no pending draft for this event")
            return Result(NOT_PENDING, event_id, run_id, "no draft is waiting for approval for this event_id")
        return self._apply_decision(event_id, Decision(approve, reviewer, reason), log, run_id)

    def _apply_decision(self, eid: str, decision: Decision, log: StructuredLogger, run_id: str) -> Result:
        approval = {"approved": decision.approved, "reviewer": decision.reviewer, "reason": decision.reason}
        if not decision.approved:
            self.store.put(eid, status=st.DECLINED, approval=approval)
            log.log(eid, "approval", "INFO", "human declined; nothing sent", reviewer=decision.reviewer,
                    reason=decision.reason)
            res = Result(DECLINED, eid, run_id, "declined by reviewer; no external action taken", approval)
            log.log(eid, "result", "INFO", "run finished", status=res.status)
            return res
        self.store.put(eid, approval=approval)
        log.log(eid, "approval", "INFO", "human approved", reviewer=decision.reviewer)
        return self._publish(eid, log, run_id, honour_simulation=True)

    # -------------------------------------------------------------- publish
    def _publish(self, eid: str, log: StructuredLogger, run_id: str, honour_simulation: bool) -> Result:
        rec = self.store.get(eid)
        sim = rec["event"].get("simulate", {}) if honour_simulation else {}

        def attempt_fn(attempt: int) -> dict[str, str]:
            return self.publisher.publish(
                eid, rec["announcement"], attempt,
                failures_to_inject=sim.get("publisher_failures", 0),
                permanent_failure=sim.get("permanent_failure", False),
            )

        def on_failure(attempt: int, exc: Exception, delay: float | None) -> None:
            log.log(eid, "publish", "WARN", f"attempt {attempt}/{self.max_attempts} failed",
                    error=str(exc), retry_in_seconds=delay)

        try:
            out, attempts = call_with_retries(
                attempt_fn, self.max_attempts, self.base_delay, sleep=self.sleep, on_failure=on_failure)
        except RetriesExhausted as exc:
            self._dead_letter(eid, rec, str(exc.last_error), exc.attempts)
            self.store.put(eid, status=st.FAILED, attempts=exc.attempts, last_error=str(exc.last_error))
            log.log(eid, "publish", "ERROR", "publish failed; moved to dead-letter", attempts=exc.attempts,
                    error=str(exc.last_error))
            res = Result(FAILED, eid, run_id, "publish failed after bounded retries; draft kept in dead_letter/",
                         {"attempts": exc.attempts, "error": str(exc.last_error)})
            log.log(eid, "result", "INFO", "run finished", status=res.status)
            return res

        (self.dead_letter_dir / f"{eid}.json").unlink(missing_ok=True)  # resolved by a successful replay
        self.store.put(eid, status=st.PUBLISHED, attempts=attempts, message_id=out["message_id"], last_error=None)
        log.log(eid, "publish", "INFO", "published to mock outbox", attempts=attempts, message_id=out["message_id"],
                recovered_after_retry=attempts > 1)
        res = Result(PUBLISHED, eid, run_id, "announcement published to the mock outbox",
                     {"attempts": attempts, "recovered_after_retry": attempts > 1, **out})
        log.log(eid, "result", "INFO", "run finished", status=res.status)
        return res

    def replay_failed(self) -> list[Result]:
        """Re-publish dead-lettered events that were already human-approved.

        Intended for use once the connector is healthy again, so simulated
        failures are NOT applied. The earlier approval is re-used.
        """
        results = []
        for eid, rec in self.store.all().items():
            if rec["status"] == st.FAILED and rec.get("approval") and rec["approval"]["approved"]:
                run_id = uuid.uuid4().hex[:8]
                log = StructuredLogger(self.log_path, run_id, self.echo)
                log.log(eid, "trigger", "INFO", "replaying dead-lettered event (connector healthy)")
                results.append(self._publish(eid, log, run_id, honour_simulation=False))
        return results

    # -------------------------------------------------------------- helpers
    def _save_draft(self, eid: str, announcement: dict[str, Any]) -> None:
        self.drafts_dir.mkdir(parents=True, exist_ok=True)
        (self.drafts_dir / f"{eid}.md").write_text(announcement["body_markdown"], encoding="utf-8")

    def _dead_letter(self, eid: str, rec: dict[str, Any], error: str, attempts: int) -> None:
        self.dead_letter_dir.mkdir(parents=True, exist_ok=True)
        (self.dead_letter_dir / f"{eid}.json").write_text(
            json.dumps({"event_id": eid, "error": error, "attempts": attempts, "announcement": rec["announcement"]},
                       indent=2),
            encoding="utf-8",
        )
