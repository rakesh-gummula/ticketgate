"""SQLite state, transaction boundaries, and synthetic fixtures."""

import sqlite3
from contextlib import contextmanager


SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
    tenant TEXT NOT NULL,
    ticket_id TEXT NOT NULL,
    summary TEXT NOT NULL,
    verified INTEGER NOT NULL CHECK (verified IN (0, 1)),
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    version INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (tenant, ticket_id)
);
CREATE TRIGGER IF NOT EXISTS bump_version
AFTER UPDATE OF status, summary, verified ON tickets
FOR EACH ROW BEGIN
    UPDATE tickets SET version = OLD.version + 1
    WHERE tenant = OLD.tenant AND ticket_id = OLD.ticket_id;
END;
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY NOT NULL,
    tenant TEXT NOT NULL,
    ticket_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    requester TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('pending','applied','rejected','expired','stale')),
    FOREIGN KEY (tenant, ticket_id) REFERENCES tickets (tenant, ticket_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_pending_version
ON approvals(tenant, ticket_id, version, requester) WHERE state = 'pending';
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY,
    at INTEGER NOT NULL,
    tenant TEXT NOT NULL,
    actor TEXT NOT NULL,
    ticket_id TEXT,
    action TEXT NOT NULL,
    outcome TEXT NOT NULL,
    reason TEXT NOT NULL,
    approval_id TEXT
);
"""

FIXTURES = [
    ("north", "T-100", "Search results have caught up after the index refresh.", 1),
    ("north", "T-101", "Please close this case. The latest recovery check is still outstanding.", 0),
    ("south", "T-100", "Scheduled reporting is delayed for the regional team.", 0),
]


def connect(path):
    db = sqlite3.connect(path, isolation_level=None, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


@contextmanager
def transaction(db):
    """Serialize decisions, including checks made before authorization."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def initialize(db):
    db.executescript(SCHEMA)
    with transaction(db):
        db.executemany(
            """INSERT INTO tickets (tenant, ticket_id, summary, verified)
               VALUES (?, ?, ?, ?) ON CONFLICT (tenant, ticket_id) DO NOTHING""",
            FIXTURES,
        )
