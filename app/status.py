"""Status tracking (FR-10, Processing rule 5).

Report order: Received -> AI Suggested -> (Awaiting Tenant Info / Escalated) -> Approved
-> Dispatched -> Closed. Other transitions are blocked.

Interpretations needed to make the rule workable (documented in the README):
  * Received -> Escalated / Approved: when the AI is unavailable the case stays Received
    (labeled Unclassified); keyword emergencies still escalate and a coordinator can
    triage it by hand.
  * Awaiting Tenant Info -> AI Suggested: the tenant's answer is re-run through the AI.
  * Any open status -> Closed: a coordinator rejection closes the request (reason required).
  * Approved -> Approved is allowed for retrying a failed notification.
"""
from . import audit, clock, db

RECEIVED = "Received"
AI_SUGGESTED = "AI Suggested"
AWAITING_TENANT = "Awaiting Tenant Info"
ESCALATED = "Escalated"
APPROVED = "Approved"
DISPATCHED = "Dispatched"
CLOSED = "Closed"

ALL = [RECEIVED, AI_SUGGESTED, AWAITING_TENANT, ESCALATED, APPROVED, DISPATCHED, CLOSED]

ALLOWED = {
    RECEIVED: {AI_SUGGESTED, ESCALATED, APPROVED, AWAITING_TENANT, CLOSED},
    AI_SUGGESTED: {AWAITING_TENANT, ESCALATED, APPROVED, CLOSED},
    AWAITING_TENANT: {AI_SUGGESTED, ESCALATED, APPROVED, CLOSED},
    ESCALATED: {APPROVED, AWAITING_TENANT, CLOSED},
    APPROVED: {DISPATCHED},
    DISPATCHED: {CLOSED},
    CLOSED: set(),
}


class TransitionError(ValueError):
    pass


def transition(case_id: int, new_status: str, user_id: str, reason: str | None = None) -> None:
    conn = db.get()
    row = conn.execute("SELECT status FROM cases WHERE id=?", (case_id,)).fetchone()
    if row is None:
        raise KeyError(case_id)
    old = row["status"]
    if old == new_status:
        return
    if new_status not in ALLOWED[old]:
        raise TransitionError(f"Transition {old} -> {new_status} is not allowed")
    conn.execute("UPDATE cases SET status=?, updated_at=? WHERE id=?", (new_status, clock.iso(), case_id))
    audit.record(case_id, user_id, "status_change", old, new_status, reason)
