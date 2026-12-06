"""Internal staff alerts (emergency escalations, overdue reviews, failed notifications).
These go only to the coordinator/manager, never outside the firm, so they need no approval."""
from . import clock, db


def create(case_id: int | None, kind: str, recipients: list[str], message: str) -> int:
    cur = db.get().execute(
        "INSERT INTO alerts(case_id, at, kind, recipients, message) VALUES (?,?,?,?,?)",
        (case_id, clock.iso(), kind, ",".join(recipients), message),
    )
    return cur.lastrowid


def exists(case_id: int, kind: str) -> bool:
    return db.get().execute("SELECT 1 FROM alerts WHERE case_id=? AND kind=?", (case_id, kind)).fetchone() is not None


# Alerts that only matter while a case still waits for a decision. Once the case is
# Approved, Dispatched or Closed they are resolved and no longer shown (they stay in the table).
RESOLVED_BY_DECISION = ("emergency", "overdue", "manager_approval")
DECIDED_STATUSES = ("Approved", "Dispatched", "Closed")


def for_role(role: str, include_ack: bool = False) -> list[dict]:
    q = ("SELECT a.* FROM alerts a LEFT JOIN cases c ON c.id = a.case_id "
         "WHERE (',' || a.recipients || ',') LIKE ? "
         "AND NOT (a.kind IN (?,?,?) AND c.status IN (?,?,?))")
    if not include_ack:
        q += " AND a.acknowledged=0"
    rows = db.get().execute(q + " ORDER BY a.id DESC LIMIT 200",
                            (f"%,{role},%", *RESOLVED_BY_DECISION, *DECIDED_STATUSES)).fetchall()
    return [dict(r) for r in rows]


def acknowledge(alert_id: int) -> None:
    db.get().execute("UPDATE alerts SET acknowledged=1 WHERE id=?", (alert_id,))