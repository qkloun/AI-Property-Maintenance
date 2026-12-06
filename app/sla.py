"""Deadline + SLA monitor (FR-11, Processing rule 6)."""
from datetime import datetime, timedelta

from . import alerts, clock, config, db, status


def effective_urgency(case: dict) -> str | None:
    if case["escalated"]:
        return "emergency"
    if case["final_decision"]:
        return case["final_decision"]["urgency"]
    if case["ai_suggestion"]:
        return case["ai_suggestion"]["urgency"]
    return None


def review_deadline(case: dict) -> datetime:
    """Deadline for the first human review. Clock restarts when a tenant answers questions."""
    last_reply = db.get().execute("SELECT MAX(at) AS at FROM tenant_replies WHERE case_id=?", (case["id"],)).fetchone()["at"]
    start = datetime.fromisoformat(last_reply or case["submitted_at"])
    urg = effective_urgency(case)
    seconds = config.REVIEW_DEADLINES.get(urg, config.UNCLASSIFIED_DEADLINE)
    return start + timedelta(seconds=seconds)


def is_overdue(case: dict, now: datetime | None = None) -> bool:
    if case["reviewed_at"] or case["status"] in (status.CLOSED, status.APPROVED, status.DISPATCHED):
        return False
    return (now or clock.now()) > review_deadline(case)


def check_overdue() -> list[int]:
    """Alert the coordinator and manager once per overdue case. Returns newly alerted case IDs."""
    rows = db.get().execute(
        "SELECT * FROM cases WHERE reviewed_at IS NULL AND status NOT IN (?,?,?)",
        (status.CLOSED, status.APPROVED, status.DISPATCHED),
    ).fetchall()
    fired = []
    now = clock.now()
    for r in rows:
        case = db.row_to_case(r)
        if is_overdue(case, now) and not alerts.exists(case["id"], "overdue"):
            urg = effective_urgency(case) or "unclassified"
            alerts.create(case["id"], "overdue", ["coordinator", "manager"],
                          f"OVERDUE: case #{case['id']} ({urg}, unit {case['unit_id']}) passed its review deadline "
                          f"of {review_deadline(case).strftime('%H:%M %b %d')}")
            fired.append(case["id"])
    return fired
