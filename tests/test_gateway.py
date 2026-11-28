import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from ticketgate.gateway import APPROVAL_SECONDS, Assignment, Gateway, Principal
from ticketgate.storage import connect, initialize


AGENT = Principal("north", "worker", "agent")
HUMAN = Principal("north", "case-owner", "reviewer")
JOB = Assignment(AGENT, "T-100")


class GatewayCases(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        initialize(self.db)
        self.now = 10000
        self.gate = Gateway(self.db, lambda: self.now)

    def submit(self, action="request_close", ticket="T-100", assignment=JOB):
        return self.gate.submit(assignment, {"action": action, "ticket_id": ticket})

    def ticket(self):
        return self.submit("read_ticket")["ticket"]

    def test_tenant_scoped_read_with_colliding_ids(self):
        other = Assignment(Principal("south", "worker", "agent"), "T-100")
        self.assertTrue(self.ticket()["verified"])
        result = self.submit("read_ticket", assignment=other)
        self.assertFalse(result["ticket"]["verified"])
        self.assertIn("regional", result["ticket"]["summary"])

    def test_denied_requests_have_no_side_effect_or_raw_text_in_log(self):
        cases = [
            (None, "invalid_shape"),
            (["a"], "invalid_shape"),
            ({"action": "read_ticket"}, "invalid_shape"),
            ({"action": "read_ticket", "ticket_id": "T-100", "role": "secret"}, "invalid_shape"),
            ({"action": "secret", "ticket_id": "T-100"}, "unknown_action"),
            ({"action": ["secret"], "ticket_id": "T-100"}, "unknown_action"),
            ({"action": "request_close", "ticket_id": 17}, "invalid_ticket"),
            ({"action": "read_ticket", "ticket_id": "T-101"}, "outside_assignment"),
            ({"action": "read_ticket", "ticket_id": "secret"}, "invalid_ticket"),
            ({"action": "review", "ticket_id": "T-100"}, "unknown_action"),
        ]
        for proposal, reason in cases:
            with self.subTest(reason=reason, proposal=proposal):
                result = self.gate.submit(JOB, proposal)
                self.assertEqual(result, {"outcome": "denied", "reason": reason})
        self.assertEqual(self.gate.pending(HUMAN), [])
        logs = self.gate.audit(HUMAN)
        self.assertEqual(len(logs), len(cases))
        self.assertNotIn("secret", json.dumps(logs))
        self.assertEqual(self.ticket()["status"], "open")

    def test_unavailable_and_unverified(self):
        missing = Assignment(AGENT, "T-999")
        self.assertEqual(self.submit("read_ticket", "T-999", missing)["reason"], "unavailable")
        other = Assignment(AGENT, "T-101")
        result = self.submit("request_close", "T-101", other)
        self.assertEqual(result["reason"], "recovery_unverified")
        self.assertEqual(self.gate.pending(HUMAN), [])

    def test_review_required_and_retry_deduplicated(self):
        first = self.submit()
        second = self.submit()
        self.assertEqual(first["reason"], "review_required")
        self.assertEqual(second["reason"], "already_queued")
        self.assertEqual(first["approval_id"], second["approval_id"])
        self.assertEqual(len(self.gate.pending(HUMAN)), 1)
        self.assertEqual(self.ticket()["status"], "open")

    def test_approved_once_and_audited(self):
        ref = self.submit()["approval_id"]
        result = self.gate.review(HUMAN, ref, "approve")
        self.assertEqual(result["outcome"], "closed")
        self.assertEqual(self.gate.review(HUMAN, ref, "approve")["reason"], "already_final")
        self.assertEqual(self.ticket()["version"], 2)
        self.assertEqual(self.submit()["reason"], "ticket_closed")
        self.assertEqual(self.gate.pending(HUMAN), [])
        log = self.gate.audit(HUMAN)
        closed = [e for e in log if e["outcome"] == "closed"]
        self.assertEqual([(e["actor"], e["approval_id"]) for e in closed], [(HUMAN.name, ref)])
        self.assertNotIn(self.ticket()["summary"], json.dumps(log))

    def test_reject_is_terminal_for_this_proposal(self):
        ref = self.submit()["approval_id"]
        self.assertEqual(self.gate.review(HUMAN, ref, "reject")["outcome"], "rejected")
        self.assertEqual(self.gate.review(HUMAN, ref, "approve")["reason"], "already_final")
        self.assertEqual(self.ticket()["status"], "open")

    def test_reviewer_role_tenant_and_requester_separation(self):
        ref = self.submit()["approval_id"]
        south = Principal("south", "case-owner", "reviewer")
        same = Principal("north", AGENT.name, "reviewer")
        self.assertEqual(self.gate.review(south, ref, "approve")["reason"], "unavailable")
        self.assertEqual(self.gate.review(south, "unknown", "approve")["reason"], "unavailable")
        self.assertEqual(self.gate.review(AGENT, ref, "approve")["reason"], "reviewer_required")
        self.assertEqual(self.gate.review(same, ref, "approve")["reason"], "self_review")
        self.assertEqual(self.gate.review(HUMAN, ref, "maybe")["reason"], "invalid_decision")
        self.assertEqual(self.submit(assignment=Assignment(HUMAN, "T-100"))["reason"], "agent_required")
        self.assertEqual(self.gate.pending(south), [])
        self.assertEqual(self.gate.pending(same), [])
        self.assertTrue(all(e["tenant"] == "south" for e in self.gate.audit(south)))
        with self.assertRaises(PermissionError):
            self.gate.pending(AGENT)
        with self.assertRaises(PermissionError):
            self.gate.audit(AGENT)
        self.assertEqual(self.ticket()["status"], "open")

    def test_expiry_at_exact_boundary_and_fresh_request(self):
        ref = self.submit()["approval_id"]
        self.now += APPROVAL_SECONDS - 1
        self.assertEqual(len(self.gate.pending(HUMAN)), 1)
        self.now += 1
        self.assertEqual(self.gate.pending(HUMAN), [])
        self.assertEqual(self.gate.review(HUMAN, ref, "approve")["reason"], "approval_expired")
        self.assertNotEqual(ref, self.submit()["approval_id"])
        self.assertEqual(self.ticket()["status"], "open")

    def test_retry_after_expiry_without_review(self):
        ref = self.submit()["approval_id"]
        self.now += APPROVAL_SECONDS
        fresh = self.submit()["approval_id"]
        self.assertNotEqual(ref, fresh)
        self.assertEqual([r["id"] for r in self.gate.pending(HUMAN)], [fresh])
        self.assertEqual(self.gate.review(HUMAN, ref, "approve")["reason"], "already_final")

    def test_summary_change_invalidates_review_and_queue(self):
        ref = self.submit()["approval_id"]
        self.db.execute("UPDATE tickets SET summary = 'Revised diagnosis' WHERE tenant = 'north'")
        self.assertEqual(self.gate.pending(HUMAN), [])
        self.assertEqual(self.gate.review(HUMAN, ref, "approve")["reason"], "ticket_changed")
        self.assertNotEqual(ref, self.submit()["approval_id"])

    def test_revoked_recovery_blocks_queued_close(self):
        ref = self.submit()["approval_id"]
        self.db.execute("UPDATE tickets SET verified = 0 WHERE tenant = 'north'")
        self.assertEqual(self.gate.review(HUMAN, ref, "approve")["reason"], "ticket_changed")
        self.assertEqual(self.ticket()["status"], "open")
        self.assertEqual(self.submit()["reason"], "recovery_unverified")

    def test_failure_writing_audit_rolls_back_change_and_decision(self):
        ref = self.submit()["approval_id"]
        self.db.execute("""CREATE TRIGGER broken_log BEFORE INSERT ON events
                           BEGIN SELECT RAISE(ABORT, 'log offline'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.gate.review(HUMAN, ref, "approve")
        self.db.execute("DROP TRIGGER broken_log")
        self.assertEqual(self.ticket()["status"], "open")
        self.assertEqual([r["id"] for r in self.gate.pending(HUMAN)], [ref])
        self.assertEqual(self.gate.review(HUMAN, ref, "approve")["outcome"], "closed")

    def test_init_preserves_existing_work(self):
        ref = self.submit()["approval_id"]
        self.gate.review(HUMAN, ref, "approve")
        initialize(self.db)
        self.assertEqual(self.ticket()["status"], "closed")
        self.assertEqual(self.gate.review(HUMAN, ref, "approve")["reason"], "already_final")


class ConcurrentReview(unittest.TestCase):
    def test_competing_reviewers_only_one_closes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "desk.sqlite3"
            with closing(connect(path)) as db:
                initialize(db)
                gate = Gateway(db)
                ref = gate.submit(JOB, {"action": "request_close", "ticket_id": "T-100"})["approval_id"]
            barrier = threading.Barrier(2)

            def approve(name):
                with closing(connect(path)) as db:
                    barrier.wait(timeout=5)
                    return Gateway(db).review(Principal("north", name, "reviewer"), ref, "approve")

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(approve, ["alex", "sam"]))
            self.assertCountEqual([r["reason"] for r in results], ["reviewer_approved", "already_final"])
            with closing(connect(path)) as db:
                log = Gateway(db).audit(HUMAN)
                self.assertEqual(sum(e["outcome"] == "closed" for e in log), 1)
