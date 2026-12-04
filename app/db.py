"""Case + state store (built first: every other component depends on it)."""
import json
import sqlite3
import threading

from . import config

_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    unit_id         TEXT NOT NULL,
    channel         TEXT NOT NULL,
    submitted_at    TEXT NOT NULL,
    message         TEXT NOT NULL,          -- redacted message text (what the AI may see)
    has_photo       INTEGER NOT NULL DEFAULT 0,
    status          TEXT NOT NULL,
    owner           TEXT NOT NULL DEFAULT 'coordinator',  -- coordinator | manager queue
    review_label    TEXT NOT NULL,
    ai_suggestion   TEXT,                   -- JSON: original AI output, never overwritten
    final_decision  TEXT,                   -- JSON: coordinator's version
    escalated       INTEGER NOT NULL DEFAULT 0,
    escalation_reason TEXT,
    priority_review INTEGER NOT NULL DEFAULT 0,
    estimated_cost  REAL,
    needs_manager   INTEGER NOT NULL DEFAULT 0,
    manager_reason  TEXT,
    reviewed_at     TEXT,
    updated_at      TEXT NOT NULL
);
-- Tenant contact info lives apart from the case and is never sent to the AI (NFR-01).
CREATE TABLE IF NOT EXISTS tenant_contacts (
    case_id INTEGER PRIMARY KEY REFERENCES cases(id),
    name TEXT, phone TEXT, email TEXT
);
CREATE TABLE IF NOT EXISTS attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER REFERENCES cases(id),
    filename TEXT, content_type TEXT, data BLOB      -- stored, not analyzed (FR-01)
);
CREATE TABLE IF NOT EXISTS tenant_replies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER REFERENCES cases(id),
    at TEXT, message TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER,
    at TEXT NOT NULL,
    user_id TEXT NOT NULL,                  -- 'system' for automated steps
    action TEXT NOT NULL,
    before_value TEXT,
    after_value TEXT,
    reason TEXT
);
CREATE TABLE IF NOT EXISTS prompt_log (       -- every prompt sent to the model (NFR-01 inspection)
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER, at TEXT, provider TEXT, model_version TEXT, prompt_version TEXT,
    prompt TEXT, response TEXT, latency_ms INTEGER, ok INTEGER
);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER, at TEXT, kind TEXT, recipients TEXT, message TEXT,
    acknowledged INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS outbox (           -- simulated Notification service
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER, at TEXT, recipient_type TEXT, recipient TEXT,
    kind TEXT, body TEXT, approved_by TEXT, approval_audit_id INTEGER, delivered INTEGER
);
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY, password_hash TEXT, salt TEXT, role TEXT, display_name TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY, username TEXT, created_at TEXT
);
"""


def connect(path: str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or config.DB_PATH, check_same_thread=False, isolation_level=None, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 15000")
    conn.executescript(SCHEMA)
    return conn


# One connection per thread (FastAPI runs sync handlers and background tasks in a thread pool).
_path = config.DB_PATH
_generation = 0
_lock = threading.RLock()


def get() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is None or getattr(_local, "gen", -1) != _generation:
        conn = connect(_path)
        _local.conn, _local.gen = conn, _generation
    return conn


def use(path: str) -> sqlite3.Connection:
    """Point the store at a different database (used by tests and the eval script)."""
    global _path, _generation
    _path = path
    _generation += 1
    return get()


def lock():
    return _lock


def row_to_case(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    for key in ("ai_suggestion", "final_decision"):
        d[key] = json.loads(d[key]) if d[key] else None
    for key in ("has_photo", "escalated", "priority_review", "needs_manager"):
        d[key] = bool(d[key])
    return d
