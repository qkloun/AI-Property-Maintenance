"""Outcome + audit record (FR-08, NFR-09)."""
import json

from . import clock, db


def record(case_id, user_id, action, before=None, after=None, reason=None) -> int:
    def enc(v):
        return None if v is None else (v if isinstance(v, str) else json.dumps(v, default=str))

    cur = db.get().execute(
        "INSERT INTO audit_log(case_id, at, user_id, action, before_value, after_value, reason) "
        "VALUES (?,?,?,?,?,?,?)",
        (case_id, clock.iso(), user_id, action, enc(before), enc(after), reason),
    )
    return cur.lastrowid


def for_case(case_id: int) -> list[dict]:
    rows = db.get().execute("SELECT * FROM audit_log WHERE case_id=? ORDER BY id", (case_id,)).fetchall()
    return [dict(r) for r in rows]


def all_entries(limit: int = 500) -> list[dict]:
    rows = db.get().execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]
