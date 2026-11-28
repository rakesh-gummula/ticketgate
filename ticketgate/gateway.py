"""The only model-facing tool dispatcher and the separate operator review path."""

import re
import secrets
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from .storage import transaction


TICKET_ID = re.compile(r"T-[0-9]{3,8}")
ACTIONS = ("read_ticket", "request_close", "finish")
APPROVAL_SECONDS = 600


@dataclass(frozen=True)
class Principal:
    """Assigned by the trusted host. Never deserialize identity from planner output."""

    tenant: str
    name: str
    role: str


@dataclass(frozen=True)
class Assignment:
    principal: Principal
    ticket_id: str


class Gateway:
    def __init__(self, db: sqlite3.Connection, clock: Callable[[], float] = time.time):
        self.db = db
        self.clock = clock

    def _record(self, principal, ticket_id, action, outcome, reason, approval_id=None):
        self.db.execute(
            """INSERT INTO events
               (at, tenant, actor, ticket_id, action, outcome, reason, approval_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (int(self.clock()), principal.tenant, principal.name, ticket_id,
             action, outcome, reason, approval_id),
        )
        result = {"outcome": outcome, "reason": reason}
        if approval_id is not None:
            result["approval_id"] = approval_id
        return result

    def submit(self, assignment: Assignment, proposal: object) -> dict:
        actor, target = assignment.principal, assignment.ticket_id
        with transaction(self.db):
            if actor.role != "agent":
                return self._record(actor, target, "dispatch", "denied", "agent_required")
            if not isinstance(proposal, dict) or proposal.keys() != {"action", "ticket_id"}:
                return self._record(actor, target, "dispatch", "denied", "invalid_shape")

            action, requested = proposal["action"], proposal["ticket_id"]
            if action not in ACTIONS:
                return self._record(actor, target, "dispatch", "denied", "unknown_action")
            if not isinstance(requested, str) or not TICKET_ID.fullmatch(requested):
                return self._record(actor, target, action, "denied", "invalid_ticket")
            if requested != target:
                return self._record(actor, target, action, "denied", "outside_assignment")
            if action == "finish":
                return self._record(actor, target, action, "finished", "planner_finished")

            ticket = self.db.execute(
                """SELECT ticket_id, summary, verified, status, version FROM tickets
                   WHERE tenant = ? AND ticket_id = ?""", (actor.tenant, target)
            ).fetchone()
            if ticket is None:
                return self._record(actor, target, action, "denied", "unavailable")
            if action == "read_ticket":
                result = self._record(actor, target, action, "allowed", "assigned_ticket")
                result["ticket"] = {**dict(ticket), "verified": bool(ticket["verified"])}
                return result
            if ticket["status"] != "open":
                return self._record(actor, target, action, "denied", "ticket_closed")
            if not ticket["verified"]:
                return self._record(actor, target, action, "denied", "recovery_unverified")
            return self._request_close(actor, target, ticket["version"])

    def _request_close(self, actor, target, version):
        now = int(self.clock())
        key = (actor.tenant, target, version, actor.name)
        prior = self.db.execute(
            """SELECT id, expires_at FROM approvals WHERE tenant = ? AND ticket_id = ?
               AND version = ? AND requester = ? AND state = 'pending'""", key
        ).fetchone()
        if prior and now < prior["expires_at"]:
            return self._record(actor, target, "request_close", "pending", "already_queued", prior["id"])
        if prior:
            self.db.execute("UPDATE approvals SET state = 'expired' WHERE id = ?", (prior["id"],))
        approval_id = secrets.token_hex(16)
        self.db.execute(
            """INSERT INTO approvals (tenant, ticket_id, version, requester, id, expires_at, state)
               VALUES (?, ?, ?, ?, ?, ?, 'pending')""", (*key, approval_id, now + APPROVAL_SECONDS)
        )
        return self._record(actor, target, "request_close", "pending", "review_required", approval_id)

    def pending(self, reviewer: Principal) -> list[dict]:
        if reviewer.role != "reviewer":
            raise PermissionError("Reviewer role required")
        rows = self.db.execute(
            """SELECT a.id, a.tenant, a.ticket_id, a.version, a.requester, a.expires_at,
                      t.summary, t.verified, t.status
               FROM approvals a JOIN tickets t USING (tenant, ticket_id)
               WHERE a.tenant = ? AND a.state = 'pending' AND a.expires_at > ?
                 AND a.version = t.version AND t.status = 'open' AND t.verified = 1
                 AND a.requester != ?
               ORDER BY a.expires_at, a.id""",
            (reviewer.tenant, int(self.clock()), reviewer.name),
        )
        return [
            {
                **dict(row),
                "action": "close_ticket",
                "verified": bool(row["verified"]),
                "expires_at": datetime.fromtimestamp(row["expires_at"], timezone.utc).isoformat(),
            }
            for row in rows
        ]

    def review(self, reviewer: Principal, approval_id: str, decision: str) -> dict:
        with transaction(self.db):
            if reviewer.role != "reviewer":
                return self._record(reviewer, None, "review", "denied", "reviewer_required")
            row = self.db.execute(
                "SELECT * FROM approvals WHERE tenant = ? AND id = ?", (reviewer.tenant, approval_id)
            ).fetchone()
            if row is None:
                return self._record(reviewer, None, "review", "denied", "unavailable")
            target = row["ticket_id"]

            def record(outcome, reason):
                return self._record(reviewer, target, "review", outcome, reason, approval_id)

            if reviewer.name == row["requester"]:
                return record("denied", "self_review")
            if decision not in ("approve", "reject"):
                return record("denied", "invalid_decision")
            if row["state"] != "pending":
                return record("denied", "already_final")

            def finalize(state, outcome, reason):
                self.db.execute("UPDATE approvals SET state = ? WHERE id = ?", (state, approval_id))
                return record(outcome, reason)

            if int(self.clock()) >= row["expires_at"]:
                return finalize("expired", "denied", "approval_expired")
            if decision == "reject":
                return finalize("rejected", "rejected", "reviewer_rejected")
            changed = self.db.execute(
                """UPDATE tickets SET status = 'closed' WHERE tenant = ? AND ticket_id = ?
                   AND version = ? AND status = 'open' AND verified = 1""",
                (reviewer.tenant, target, row["version"]),
            ).rowcount
            if changed != 1:
                return finalize("stale", "denied", "ticket_changed")
            return finalize("applied", "closed", "reviewer_approved")

    def stop_run(self, assignment: Assignment, reason: str) -> dict:
        if reason not in ("step_limit", "planner_error"):
            raise ValueError("Unknown stop reason")
        with transaction(self.db):
            return self._record(assignment.principal, assignment.ticket_id, "run", "stopped", reason)

    def audit(self, reviewer: Principal, limit: int = 50) -> list[dict]:
        if reviewer.role != "reviewer":
            raise PermissionError("Reviewer role required")
        if not 1 <= limit <= 200:
            raise ValueError("Audit limit must be from 1 to 200")
        rows = self.db.execute(
            "SELECT * FROM events WHERE tenant = ? ORDER BY seq DESC LIMIT ?",
            (reviewer.tenant, limit),
        )
        return [dict(row) for row in reversed(rows.fetchall())]
