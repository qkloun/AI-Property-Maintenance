"""Simulated Notification service. The ONLY exit path to vendors and tenants.

FR-07 / NFR-09: send() refuses anything that has no matching human approval entry in the audit log.
"""
from . import clock, db

APPROVAL_ACTIONS = {"approve", "manager_approve", "approve_tenant_message", "retry_notification"}

# Toggle for tests/demos: simulate the outside provider failing.
simulate_failure = False


class NotApproved(PermissionError):
    pass


class DeliveryFailed(RuntimeError):
    pass


def send(case_id: int, recipient_type: str, recipient: str, kind: str, body: str, approval_audit_id: int | None) -> int:
    conn = db.get()
    if approval_audit_id is None:
        raise NotApproved("No approval recorded — outbound message blocked")
    appr = conn.execute("SELECT * FROM audit_log WHERE id=?", (approval_audit_id,)).fetchone()
    if appr is None or appr["case_id"] != case_id or appr["action"] not in APPROVAL_ACTIONS:
        raise NotApproved("Approval entry does not match this case — outbound message blocked")
    user = conn.execute("SELECT role FROM users WHERE username=?", (appr["user_id"],)).fetchone()
    if user is None or user["role"] not in ("coordinator", "manager"):
        raise NotApproved("Approver is not an authorized human user — outbound message blocked")
    delivered = 0 if simulate_failure else 1
    cur = conn.execute(
        "INSERT INTO outbox(case_id, at, recipient_type, recipient, kind, body, approved_by, approval_audit_id, delivered) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (case_id, clock.iso(), recipient_type, recipient, kind, body, appr["user_id"], approval_audit_id, delivered),
    )
    if not delivered:
        raise DeliveryFailed("Notification provider did not accept the message (simulated)")
    return cur.lastrowid


def outbox(limit: int = 200) -> list[dict]:
    return [dict(r) for r in db.get().execute("SELECT * FROM outbox ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
