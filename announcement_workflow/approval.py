"""Node 5 - HUMAN APPROVAL GATE.

Nothing is published until a person approves the drafted announcement.
Three ways to supply the decision:

  * PromptApprover  - interactive terminal prompt (shows the draft)
  * PresetApprover  - decision given up-front (CLI flag / tests / demo)
  * none            - workflow parks the draft as PENDING_APPROVAL and a
                      later `approve` call (CLI or webhook endpoint) resumes it
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


@dataclass
class Decision:
    approved: bool
    reviewer: str
    reason: str = ""


Approver = Callable[[str, dict[str, Any]], Decision]


class PresetApprover:
    def __init__(self, approved: bool, reviewer: str = "cli-reviewer", reason: str = ""):
        self._decision = Decision(approved, reviewer, reason)

    def __call__(self, event_id: str, announcement: dict[str, Any]) -> Decision:
        return self._decision


class PromptApprover:
    def __init__(self, reviewer: str = "terminal-reviewer"):
        self.reviewer = reviewer

    def __call__(self, event_id: str, announcement: dict[str, Any]) -> Decision:
        print("\n" + "=" * 60)
        print(f"DRAFT FOR APPROVAL  (event {event_id})")
        print("=" * 60)
        print(f"Subject: {announcement['subject']}\n")
        print(announcement["body_text"])
        answer = input("Publish this announcement? [y/N]: ").strip().lower()
        return Decision(answer in ("y", "yes"), self.reviewer, "interactive prompt")
