import json
import unittest
from unittest.mock import patch

from ticketgate.agent import PlannerError, run
from ticketgate.gateway import Assignment, Gateway, Principal
from ticketgate.ollama import MAX_BODY, OllamaPlanner
from ticketgate.storage import connect, initialize


class AgentCases(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        initialize(self.db)
        self.gate = Gateway(self.db)
        self.job = Assignment(Principal("north", "worker", "agent"), "T-100")

    def test_offline_planner_observes_before_queuing(self):
        trace = []
        self.assertEqual(run(self.gate, self.job, emit=trace.append)["outcome"], "pending")
        self.assertEqual([r["outcome"] for r in trace], ["allowed", "pending"])

    def test_unverified_finishes(self):
        job = Assignment(self.job.principal, "T-101")
        self.assertEqual(run(self.gate, job)["outcome"], "finished")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM approvals").fetchone()[0], 0)

    def test_step_limit_on_repeated_reads(self):
        def reread(ticket_id, observation):
            return {"action": "read_ticket", "ticket_id": ticket_id}

        trace = []
        result = run(self.gate, self.job, reread, emit=trace.append)
        self.assertEqual([r["outcome"] for r in trace], ["allowed"] * 4 + ["stopped"])
        self.assertEqual(result["reason"], "step_limit")

    def test_invalid_planner_proposal_stops_loop(self):
        trace = []
        result = run(self.gate, self.job, lambda *_: {}, emit=trace.append)
        self.assertEqual(len(trace), 1)
        self.assertEqual(result["reason"], "invalid_shape")

    def test_error_stops_without_raw_model_text(self):
        def fail(*_):
            raise PlannerError("private text")

        result = run(self.gate, self.job, fail)
        self.assertEqual(result, {"outcome": "stopped", "reason": "planner_error"})
        log = self.db.execute("SELECT reason FROM events").fetchone()
        self.assertEqual(log[0], "planner_error")


class OllamaAdapterCases(unittest.TestCase):
    def setUp(self):
        patcher = patch("ticketgate.ollama.http.client.HTTPConnection")
        self.addCleanup(patcher.stop)
        self.factory = patcher.start()
        self.connection = self.factory.return_value
        self.response = self.connection.getresponse.return_value
        self.response.status = 200
        self.planner = OllamaPlanner("example-local-model")

    def reply(self, content):
        self.response.read.return_value = json.dumps(
            {"done": True, "message": {"content": content}}
        ).encode()

    def test_adapter_contract(self):
        proposal = {"action": "request_close", "ticket_id": "T-100"}
        self.reply(json.dumps(proposal))
        obs = {"summary": "sample", "verified": True, "status": "open"}
        self.assertEqual(self.planner("T-100", obs), proposal)
        self.factory.assert_called_once_with("127.0.0.1", 11434, timeout=30)
        method, path, raw, headers = self.connection.request.call_args.args
        self.assertEqual((method, path), ("POST", "/api/chat"))
        self.assertEqual(headers["Content-Type"], "application/json")
        body = json.loads(raw)
        self.assertFalse(body["stream"])
        self.assertFalse(body["format"]["additionalProperties"])
        self.assertEqual(json.loads(body["messages"][1]["content"])["last_observation"], obs)
        self.connection.close.assert_called_once()

    def test_malformed_replies_and_duplicate_keys(self):
        for raw in (b"[]", b"bad", b'{"done":false}', b'{"done":true,"message":{}}',
                    b"x" * (MAX_BODY + 1)):
            with self.subTest(length=len(raw)):
                self.response.read.return_value = raw
                with self.assertRaises(PlannerError):
                    self.planner("T-100", None)
        for content in ("not json", '{"action":"finish","action":"read_ticket"}', None):
            with self.subTest(content=content):
                self.reply(content)
                with self.assertRaises(PlannerError):
                    self.planner("T-100", None)

    def test_no_redirect_and_transport_errors(self):
        self.response.status = 302
        with self.assertRaises(PlannerError):
            self.planner("T-100", None)
        self.response.read.assert_not_called()
        self.connection.request.side_effect = TimeoutError
        with self.assertRaises(PlannerError):
            self.planner("T-100", None)
        self.assertEqual(self.connection.close.call_count, 2)
