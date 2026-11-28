import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class OperatorWorkflow(unittest.TestCase):
    def test_persistent_review_through_public_cli(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "desk.sqlite3"

            def cli(*args, stdin="", code=0):
                command = [sys.executable, "-m", "ticketgate", "--db", str(path), *args]
                process = subprocess.run(command, input=stdin, capture_output=True, text=True)
                self.assertEqual(process.returncode, code, process.stdout + process.stderr)
                return process.stdout

            cli("queue", code=2)
            cli("init")
            cli("run", "T-100")
            ref = json.loads(cli("queue"))[0]["id"]
            cli("review", ref, stdin="\n", code=1)
            self.assertEqual(len(json.loads(cli("queue"))), 1)
            cli("review", ref, stdin="reject\n")
            self.assertEqual(json.loads(cli("queue")), [])
            cli("run", "T-100")
            fresh = json.loads(cli("queue"))[0]["id"]
            self.assertNotEqual(fresh, ref)
            cli("review", fresh, stdin="close T-100\n")
            cli("review", fresh, code=1)
            self.assertIn('"planner_finished"', cli("run", "T-100"))
            self.assertEqual(json.loads(cli("queue")), [])
            events = json.loads(cli("audit"))
            self.assertEqual(sum(e["outcome"] == "closed" for e in events), 1)

    def test_demo_exercises_independent_denials(self):
        demo = subprocess.run([sys.executable, "-m", "ticketgate", "demo"],
                              check=True, capture_output=True, text=True)
        for reason in ("review_required", "recovery_unverified", "outside_assignment"):
            self.assertIn(reason, demo.stdout)
