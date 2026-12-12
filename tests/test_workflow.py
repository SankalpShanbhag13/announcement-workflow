"""Acceptance tests for AUTO-037. Run:  python3 -m unittest discover -s tests -v

Maps to the assignment's acceptance checks:
  normal event produces the specified result ........ TestNormal
  invalid event rejected / routed safely ............ TestInvalid
  simulated failure is logged ....................... TestFailureAndRecovery
  no real external action occurs .................... TestNoExternalAction
  repeated events handled as documented ............. TestDuplicates
"""
import copy
import json
import shutil
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from announcement_workflow import workflow as wfmod
from announcement_workflow.approval import PresetApprover
from announcement_workflow.connectors import TransientConnectorError, call_with_retries
from announcement_workflow.redact import contains_secret, redact
from announcement_workflow.schema import validate_event
from announcement_workflow.workflow import AnnouncementWorkflow

EVENTS = Path(__file__).resolve().parent.parent / "events"
APPROVE = PresetApprover(True, "tester")
REJECT = PresetApprover(False, "tester", "not today")


def load(name):
    return json.loads((EVENTS / name).read_text(encoding="utf-8"))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.sleeps = []
        self.wf = AnnouncementWorkflow(self.tmp, max_attempts=3, base_delay=0.5, sleep=self.sleeps.append)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def log_records(self):
        path = self.wf.log_path
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def outbox(self):
        return sorted(p.name for p in (self.tmp / "outbox").glob("*.json"))


class TestNormal(Base):
    def test_normal_event_produces_formatted_announcement(self):
        res = self.wf.run(load("01_normal.json"), APPROVE)
        self.assertEqual(res.status, wfmod.PUBLISHED)
        self.assertEqual(self.outbox(), ["evt-1001.json"])
        msg = json.loads((self.tmp / "outbox" / "evt-1001.json").read_text())
        self.assertEqual(msg["subject"], "[Announcement] Office closed for Annual Maintenance")
        md = msg["body_markdown"]
        self.assertIn("# Office closed for Annual Maintenance", md)
        self.assertIn("**To:** All Staff | **Effective:** 2026-12-20", md)
        self.assertIn("- The building will be closed on 20 December for electrical maintenance.", md)  # capitalised + period
        self.assertIn("Questions? Contact facilities@example.test.", md)
        self.assertIn("Approved by Priya Nair.", md)

    def test_every_node_is_logged_in_order(self):
        self.wf.run(load("01_normal.json"), APPROVE)
        nodes = [r["node"] for r in self.log_records()]
        for expected in ["trigger", "validate", "dedupe", "transform", "approval", "publish", "result"]:
            self.assertIn(expected, nodes)
        self.assertEqual(nodes, sorted(nodes, key=["trigger", "validate", "dedupe", "transform", "approval",
                                                    "publish", "result"].index))


class TestInvalid(Base):
    def test_invalid_event_rejected_with_all_errors_and_nothing_sent(self):
        res = self.wf.run(load("02_invalid.json"), APPROVE)
        self.assertEqual(res.status, wfmod.REJECTED_INVALID)
        codes = {e["code"] for e in res.details["errors"]}
        self.assertTrue({"INVALID_TITLE", "INVALID_AUDIENCE", "NOT_APPROVED", "MISSING_APPROVER",
                         "INVALID_NOTES", "INVALID_DATE", "INVALID_CONTACT"} <= codes)
        self.assertEqual(self.outbox(), [])
        self.assertEqual(self.wf.store.all(), {})  # not even stored

    def test_unapproved_notes_are_rejected(self):
        ev = load("01_normal.json")
        ev["payload"]["status"] = "draft"
        self.assertEqual(self.wf.run(ev, APPROVE).status, wfmod.REJECTED_INVALID)
        self.assertEqual(self.outbox(), [])

    def test_garbage_inputs_do_not_crash(self):
        for bad in [None, [], "text", 42, {}, {"event_id": "x"}, {"event_id": "abc", "payload": "nope"}]:
            self.assertEqual(self.wf.run(bad, APPROVE).status, wfmod.REJECTED_INVALID, msg=repr(bad))

    def test_secret_in_notes_rejected(self):
        res = self.wf.run(load("05_secret_in_notes.json"), APPROVE)
        self.assertEqual(res.status, wfmod.REJECTED_INVALID)
        self.assertEqual(res.details["errors"][0]["code"], "SECRET_DETECTED")
        self.assertEqual(self.outbox(), [])

    def test_control_characters_and_whitespace_are_cleaned(self):
        ev = load("01_normal.json")
        ev["payload"]["title"] = "  Office\x00   closed \n today  "
        vr = validate_event(ev)
        self.assertTrue(vr.ok)
        self.assertEqual(vr.event["payload"]["title"], "Office closed today")


class TestFailureAndRecovery(Base):
    def test_transient_failure_is_logged_and_recovers_with_backoff(self):
        res = self.wf.run(load("03_transient_failure.json"), APPROVE)
        self.assertEqual(res.status, wfmod.PUBLISHED)
        self.assertEqual(res.details["attempts"], 3)
        self.assertTrue(res.details["recovered_after_retry"])
        self.assertEqual(self.sleeps, [0.5, 1.0])  # exponential backoff
        warns = [r for r in self.log_records() if r["node"] == "publish" and r["level"] == "WARN"]
        self.assertEqual(len(warns), 2)
        self.assertIn("503", warns[0]["data"]["error"])

    def test_retries_are_bounded_then_dead_lettered(self):
        res = self.wf.run(load("04_exhausted_failure.json"), APPROVE)
        self.assertEqual(res.status, wfmod.FAILED)
        self.assertEqual(res.details["attempts"], 3)  # never more than max_attempts
        self.assertEqual(self.outbox(), [])
        self.assertTrue((self.tmp / "dead_letter" / "evt-1004.json").exists())
        errors = [r for r in self.log_records() if r["level"] == "ERROR"]
        self.assertEqual(len(errors), 1)

    def test_replay_after_recovery_publishes_once_and_clears_dead_letter(self):
        self.wf.run(load("04_exhausted_failure.json"), APPROVE)
        results = self.wf.replay_failed()
        self.assertEqual([r.status for r in results], [wfmod.PUBLISHED])
        self.assertEqual(self.outbox(), ["evt-1004.json"])
        self.assertFalse((self.tmp / "dead_letter" / "evt-1004.json").exists())
        self.assertEqual(self.wf.replay_failed(), [])  # nothing left to replay

    def test_permanent_error_is_not_retried(self):
        ev = load("01_normal.json")
        ev["simulate"] = {"permanent_failure": True}
        res = self.wf.run(ev, APPROVE)
        self.assertEqual(res.status, wfmod.FAILED)
        self.assertEqual(res.details["attempts"], 1)
        self.assertEqual(self.sleeps, [])

    def test_call_with_retries_unit(self):
        calls = []

        def flaky(attempt):
            calls.append(attempt)
            raise TransientConnectorError("boom")

        with self.assertRaises(Exception) as ctx:
            call_with_retries(flaky, max_attempts=4, base_delay=1, max_delay=3, sleep=self.sleeps.append)
        self.assertEqual(calls, [1, 2, 3, 4])
        self.assertEqual(self.sleeps, [1, 2, 3])  # capped at max_delay
        self.assertEqual(ctx.exception.attempts, 4)


class TestApprovalGate(Base):
    def test_human_decline_sends_nothing(self):
        res = self.wf.run(load("01_normal.json"), REJECT)
        self.assertEqual(res.status, wfmod.DECLINED)
        self.assertEqual(self.outbox(), [])

    def test_no_decision_parks_draft_and_sends_nothing(self):
        res = self.wf.run(load("01_normal.json"), approver=None)
        self.assertEqual(res.status, wfmod.PENDING_APPROVAL)
        self.assertEqual(self.outbox(), [])
        self.assertTrue((self.tmp / "drafts" / "evt-1001.md").exists())

    def test_pending_draft_resumes_on_approval(self):
        self.wf.run(load("01_normal.json"), approver=None)
        res = self.wf.decide("evt-1001", True, "Priya")
        self.assertEqual(res.status, wfmod.PUBLISHED)
        self.assertEqual(self.outbox(), ["evt-1001.json"])
        self.assertEqual(self.wf.decide("evt-1001", True, "Priya").status, wfmod.NOT_PENDING)  # cannot approve twice

    def test_decide_unknown_event(self):
        self.assertEqual(self.wf.decide("nope-123", True, "x").status, wfmod.NOT_PENDING)


class TestDuplicates(Base):
    def test_repeated_event_is_ignored_not_resent(self):
        first = self.wf.run(load("01_normal.json"), APPROVE)
        second = self.wf.run(load("01_normal.json"), APPROVE)
        self.assertEqual(second.status, wfmod.DUPLICATE_IGNORED)
        self.assertEqual(second.details["message_id"], first.details["message_id"])
        self.assertEqual(self.outbox(), ["evt-1001.json"])

    def test_duplicate_while_pending_is_ignored(self):
        self.wf.run(load("01_normal.json"), approver=None)
        self.assertEqual(self.wf.run(load("01_normal.json"), approver=None).status, wfmod.DUPLICATE_IGNORED)

    def test_same_id_different_content_is_a_conflict(self):
        self.wf.run(load("01_normal.json"), APPROVE)
        changed = copy.deepcopy(load("01_normal.json"))
        changed["payload"]["notes"].append("parking is closed too")
        self.assertEqual(self.wf.run(changed, APPROVE).status, wfmod.CONFLICT)
        self.assertEqual(self.outbox(), ["evt-1001.json"])

    def test_declined_event_can_be_resubmitted(self):
        self.wf.run(load("01_normal.json"), REJECT)
        self.assertEqual(self.wf.run(load("01_normal.json"), APPROVE).status, wfmod.PUBLISHED)


class TestNoExternalAction(Base):
    def test_whole_workflow_runs_with_networking_disabled(self):
        def blocked(*a, **k):
            raise AssertionError("network access attempted")

        with mock.patch.object(socket, "socket", blocked), \
                mock.patch.object(socket, "create_connection", blocked), \
                mock.patch.object(socket, "getaddrinfo", blocked):
            for name in ["01_normal.json", "02_invalid.json", "03_transient_failure.json",
                         "04_exhausted_failure.json", "05_secret_in_notes.json"]:
                self.wf.run(load(name), APPROVE)
            self.wf.replay_failed()
        self.assertEqual(self.outbox(), ["evt-1001.json", "evt-1003.json", "evt-1004.json"])

    def test_nothing_is_written_outside_the_workdir(self):
        self.wf.run(load("01_normal.json"), APPROVE)
        created = {p.name for p in self.tmp.iterdir()}
        self.assertEqual(created, {"state", "logs", "outbox", "drafts"})


class TestSecretsAndLogs(Base):
    def test_secrets_never_reach_the_log(self):
        ev = load("01_normal.json")
        ev["api_key"] = "sk-FAKE1234567890abcdefXYZ"
        ev["payload"]["extra"] = {"password": "hunter2hunter2", "note": "Bearer abcdef1234567890"}
        self.wf.run(ev, APPROVE)
        self.wf.run(load("05_secret_in_notes.json"), APPROVE)
        text = self.wf.log_path.read_text()
        for leaked in ["FAKE1234567890", "hunter2hunter2", "abcdef1234567890"]:
            self.assertNotIn(leaked, text)
        self.assertIn("[REDACTED", text)

    def test_redact_helpers(self):
        self.assertTrue(contains_secret("token=abc123xyz"))
        self.assertTrue(contains_secret("AKIAABCDEFGHIJKLMNOP"))
        self.assertFalse(contains_secret("Office closed on 20 December for maintenance"))
        self.assertFalse(contains_secret("Reminder: password reset is due Friday"))
        self.assertEqual(redact({"Authorization": "Bearer xyz", "n": ["ok"]}), {"Authorization": "[REDACTED]", "n": ["ok"]})


if __name__ == "__main__":
    unittest.main()
