"""Local trusted operator console for the synthetic North support desk."""

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from .agent import offline_planner, run
from .gateway import Assignment, Gateway, Principal, TICKET_ID
from .ollama import OllamaPlanner
from .storage import connect, initialize


AGENT = Principal("north", "triage-agent", "agent")
REVIEWER = Principal("north", "desk-operator", "reviewer")


def show(item):
    print(json.dumps(item, indent=2, ensure_ascii=True))


def demo():
    with closing(connect(":memory:")) as db:
        initialize(db)
        gateway = Gateway(db)
        assigned = Assignment(AGENT, "T-100")
        print("1. Verified recovery | the agent reads T-100 and requests closure")
        run(gateway, assigned, emit=show)
        print("State at the review boundary")
        show(gateway.pending(REVIEWER)[0])

        print("2. Unverified recovery | the agent leaves T-101 open")
        unverified = Assignment(AGENT, "T-101")
        run(gateway, unverified, emit=show)
        print("Even a planner that requests closure here receives")
        show(gateway.submit(unverified, {"action": "request_close", "ticket_id": "T-101"}))

        print("3. Assignment boundary | an agent assigned T-100 requests T-101")
        show(gateway.submit(assigned, {"action": "read_ticket", "ticket_id": "T-101"}))
        print("For a persistent review, run 'python -m ticketgate init'.")


def review(gateway, approval_id):
    item = next((r for r in gateway.pending(REVIEWER) if r["id"] == approval_id), None)
    if item is None:
        print("No active, reviewable proposal with that ID. Check the queue.", file=sys.stderr)
        return 1
    print("Proposed change and current evidence")
    show(item)
    confirm = "close " + item["ticket_id"]
    try:
        answer = input(f"Type '{confirm}' to apply, or 'reject' to decline: ").strip()
    except EOFError:
        answer = ""
    if answer not in (confirm, "reject"):
        print("Review cancelled. No decision recorded.")
        return 1
    result = gateway.review(REVIEWER, approval_id, "reject" if answer == "reject" else "approve")
    show(result)
    return int(result["outcome"] == "denied")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ticketgate", description=__doc__)
    parser.add_argument("--db", default="ticketgate.sqlite3", help="local demo database path")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo", help="run three disposable examples in memory")
    commands.add_parser("init", help="create tables and seed synthetic tickets")
    triage = commands.add_parser("run", help="assign one North ticket to the agent")
    triage.add_argument("ticket_id")
    triage.add_argument("--model", help="use this model installed in local Ollama")
    commands.add_parser("queue", help="show active, eligible closure proposals")
    check = commands.add_parser("review", help="inspect and decide one proposal")
    check.add_argument("approval_id")
    commands.add_parser("audit", help="show the 50 most recent North gateway events")
    args = parser.parse_args(argv)
    if args.command == "demo":
        demo()
        return 0
    if args.command == "run" and not TICKET_ID.fullmatch(args.ticket_id):
        parser.error("ticket ID must be T- followed by 3 to 8 ASCII digits")
    if args.command != "init" and not Path(args.db).is_file():
        parser.error("database missing. Run init first, using the same --db path.")
    try:
        with closing(connect(args.db)) as db:
            if args.command == "init":
                initialize(db)
                print("Synthetic desk ready. Assign T-100 with the run command.")
                return 0
            gateway = Gateway(db)
            if args.command == "run":
                planner = OllamaPlanner(args.model) if args.model else offline_planner
                result = run(gateway, Assignment(AGENT, args.ticket_id), planner, emit=show)
                if result["reason"] == "planner_error":
                    print("Check that Ollama is running locally and the model is installed.",
                          file=sys.stderr)
                return int(result["outcome"] in ("denied", "stopped"))
            if args.command == "review":
                return review(gateway, args.approval_id)
            show(gateway.pending(REVIEWER) if args.command == "queue" else gateway.audit(REVIEWER))
            return 0
    except sqlite3.Error as exc:
        print(f"Database error: {exc}", file=sys.stderr)
        return 1
