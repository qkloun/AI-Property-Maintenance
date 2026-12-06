"""Human workbench: approve, edit, reject, escalate (FR-07, FR-08, FR-09, NFR-04, NFR-09).

Every path to the outside world goes through here and then through notifications.send()."""
from __future__ import annotations

import json

from . import alerts, audit, clock, config, db, notifications, orchestrator, policy, status

EDITABLE = ("category", "urgency", "problem_summary", "access_notes", "vendor_type")
OPEN_FOR_REVIEW = {status.RECEIVED, status.AI_SUGGESTED, status.AWAITING_TENANT, status.ESCALATED}


class WorkbenchError(ValueError):
    pass


def _case(case_id: int) -> dict:
    c = db.row_to_case(db.get().execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone())
    if c is None:
        raise KeyError(case_id)
    return c


def _mark_reviewed(case_id: int) -> None:
    db.get().execute(
        "UPDATE cases SET reviewed_at=COALESCE(reviewed_at, ?), review_label=?, updated_at=? WHERE id=?",
        (clock.iso(), config.LABEL_REVIEWED, clock.iso(), case_id),
    )


def _tenant_recipient(case_id: int, unit_id: str) -> str:
    row = db.get().execute("SELECT * FROM tenant_contacts WHERE case_id=?", (case_id,)).fetchone()
    if row and (row["email"] or row["phone"]):
        return row["email"] or row["phone"]
    return f"Tenant, unit {unit_id}"


def build_final(case: dict, edits: dict | None) -> dict:
    ai_wo = (case["ai_suggestion"] or {}).get("work_order") or {}
    final = dict(ai_wo)
    for k in EDITABLE:
        if edits and edits.get(k) not in (None, ""):
            final[k] = str(edits[k]).strip()
    final["unit_id"] = case["unit_id"]
    if final.get("category") not in config.CATEGORIES:
        raise WorkbenchError("A valid category is required")
    if final.get("urgency") not in config.URGENCIES:
        raise WorkbenchError("A valid urgency is required")
    if not final.get("problem_summary"):
        raise WorkbenchError("A problem summary is required")
    if not final.get("vendor_type") or (edits and "category" in edits and "vendor_type" not in edits
                                         and final["category"] != ai_wo.get("category")):
        final["vendor_type"] = config.VENDOR_TYPES[final["category"]]
    final.setdefault("access_notes", "Entry permission not yet confirmed with tenant.")
    if orchestrator.word_count(orchestrator.render_work_order(final)) > config.MAX_WORK_ORDER_WORDS:
        raise WorkbenchError("Work order must be 120 words or fewer")
    return final


def approve(case_id: int, user: dict, edits: dict | None = None, estimated_cost: float | None = None,
            reason: str | None = None) -> dict:
    case = _case(case_id)
    if case["status"] not in OPEN_FOR_REVIEW:
        raise WorkbenchError(f"Case is {case['status']} and cannot be approved")
    if case["needs_manager"] and user["role"] != "manager":
        raise WorkbenchError("This case is waiting for property manager approval")

    final = build_final(case, edits)
    ai_wo = (case["ai_suggestion"] or {}).get("work_order")
    conn = db.get()
    # FR-08: record AI original vs. human final whenever they differ.
    if ai_wo is None or any(final.get(k) != ai_wo.get(k) for k in EDITABLE):
        audit.record(case_id, user["username"], "edit", ai_wo, final, reason)

    cost = estimated_cost if estimated_cost is not None else case["estimated_cost"]
    conn.execute("UPDATE cases SET final_decision=?, estimated_cost=? WHERE id=?", (json.dumps(final), cost, case_id))
    _mark_reviewed(case_id)

    mgr_reasons = policy.needs_manager(cost, final["urgency"], clock.now())
    if mgr_reasons and user["role"] != "manager":
        why = "; ".join(mgr_reasons)
        conn.execute("UPDATE cases SET needs_manager=1, owner='manager', manager_reason=? WHERE id=?", (why, case_id))
        audit.record(case_id, user["username"], "routed_to_manager", None, final, why)
        alerts.create(case_id, "manager_approval", ["manager"], f"Case #{case_id} needs your approval: {why}")
        return {"routed_to_manager": True, "reasons": mgr_reasons}

    action = "manager_approve" if user["role"] == "manager" and case["needs_manager"] else "approve"
    approval_id = audit.record(case_id, user["username"], action, ai_wo, final, reason)
    conn.execute("UPDATE cases SET needs_manager=0, owner='coordinator' WHERE id=?", (case_id,))
    status.transition(case_id, status.APPROVED, user["username"])
    return {"routed_to_manager": False, **_dispatch(case_id, final, approval_id, user)}


def _dispatch(case_id: int, final: dict, approval_id: int, user: dict) -> dict:
    """Only approved decisions reach the Notification service."""
    case = _case(case_id)
    body = orchestrator.render_work_order(final)
    try:
        notifications.send(case_id, "vendor", final["vendor_type"], "work_order", body, approval_id)
        notifications.send(
            case_id, "tenant", _tenant_recipient(case_id, case["unit_id"]), "status_update",
            f"Your maintenance request for unit {case['unit_id']} has been approved. "
            f"A {final['vendor_type'].lower()} will contact you to schedule a visit.",
            approval_id,
        )
    except notifications.DeliveryFailed as e:
        alerts.create(case_id, "notification_failed", ["coordinator"],
                      f"Case #{case_id}: notification failed ({e}). Status stays Approved — retry from the workbench.")
        return {"dispatched": False, "error": str(e)}
    status.transition(case_id, status.DISPATCHED, user["username"], "Work order sent to vendor")
    return {"dispatched": True}


def retry_notification(case_id: int, user: dict) -> dict:
    case = _case(case_id)
    if case["status"] != status.APPROVED:
        raise WorkbenchError("Only Approved cases with a failed notification can be retried")
    approval_id = audit.record(case_id, user["username"], "retry_notification", None, case["final_decision"])
    return _dispatch(case_id, case["final_decision"], approval_id, user)


def manager_return(case_id: int, user: dict, reason: str | None) -> None:
    """Manager declines the cost/after-hours approval and sends the case back to the coordinator."""
    if user["role"] != "manager":
        raise WorkbenchError("Only the property manager can do this")
    case = _case(case_id)
    if not case["needs_manager"]:
        raise WorkbenchError("Case is not waiting for manager approval")
    db.get().execute("UPDATE cases SET needs_manager=0, owner='coordinator' WHERE id=?", (case_id,))
    audit.record(case_id, user["username"], "manager_return", None, None, reason)
    alerts.create(case_id, "manager_returned", ["coordinator"],
                  f"Manager returned case #{case_id}: {reason or 'no reason given'}")


def reject(case_id: int, user: dict, reason: str | None = None) -> None:
    case = _case(case_id)
    if case["status"] not in OPEN_FOR_REVIEW:
        raise WorkbenchError(f"Case is {case['status']} and cannot be rejected")
    audit.record(case_id, user["username"], "reject", case["ai_suggestion"], None, reason)
    _mark_reviewed(case_id)
    db.get().execute("UPDATE cases SET needs_manager=0, owner='coordinator' WHERE id=?", (case_id,))
    status.transition(case_id, status.CLOSED, user["username"], reason or "Rejected by reviewer")


def send_questions(case_id: int, user: dict, questions: list[str]) -> dict:
    case = _case(case_id)
    if case["status"] not in OPEN_FOR_REVIEW:
        raise WorkbenchError(f"Case is {case['status']}; questions cannot be sent")
    qs = [q.strip() for q in questions if q and q.strip()]
    if not qs or len(qs) > config.MAX_CLARIFYING_QUESTIONS:
        raise WorkbenchError("Send one or two questions")
    ai_qs = (case["ai_suggestion"] or {}).get("clarifying_questions")
    if ai_qs != qs:
        audit.record(case_id, user["username"], "edit", {"clarifying_questions": ai_qs}, {"clarifying_questions": qs})
    approval_id = audit.record(case_id, user["username"], "approve_tenant_message", ai_qs, qs)
    _mark_reviewed(case_id)
    body = "To help us fix this faster, please answer:\n" + "\n".join(f"{i+1}. {q}" for i, q in enumerate(qs))
    try:
        notifications.send(case_id, "tenant", _tenant_recipient(case_id, case["unit_id"]), "clarifying_questions",
                           body, approval_id)
    except notifications.DeliveryFailed as e:
        alerts.create(case_id, "notification_failed", ["coordinator"], f"Case #{case_id}: questions not delivered ({e}).")
        return {"sent": False}
    status.transition(case_id, status.AWAITING_TENANT, user["username"])
    return {"sent": True}


def escalate(case_id: int, user: dict, reason: str) -> None:
    case = _case(case_id)
    if case["status"] not in (status.RECEIVED, status.AI_SUGGESTED, status.AWAITING_TENANT):
        raise WorkbenchError(f"Case is {case['status']} and cannot be escalated")
    db.get().execute("UPDATE cases SET escalated=1, escalation_reason=? WHERE id=?",
                     (f"Escalated by {user['username']}: {reason}", case_id))
    _mark_reviewed(case_id)
    status.transition(case_id, status.ESCALATED, user["username"], reason)
    alerts.create(case_id, "emergency", ["coordinator", "manager"], f"Case #{case_id} escalated by {user['username']}: {reason}")


def close(case_id: int, user: dict, reason: str | None = None) -> None:
    case = _case(case_id)
    if case["status"] != status.DISPATCHED:
        raise WorkbenchError("Only Dispatched cases can be closed as complete")
    status.transition(case_id, status.CLOSED, user["username"], reason or "Repair completed")


def add_tenant_reply(case_id: int, message: str) -> None:
    case = _case(case_id)
    if case["status"] != status.AWAITING_TENANT:
        raise WorkbenchError("This request is not waiting for tenant information")
    from . import intake
    contact = db.get().execute("SELECT name FROM tenant_contacts WHERE case_id=?", (case_id,)).fetchone()
    clean = intake.redact(message.strip(), contact["name"] if contact else None)
    if not clean:
        raise WorkbenchError("Reply is empty")
    db.get().execute("INSERT INTO tenant_replies(case_id, at, message) VALUES (?,?,?)", (case_id, clock.iso(), clean))
    audit.record(case_id, "tenant", "tenant_reply", None, clean)
    # Fresh AI pass on the new information: the case needs a new human review.
    db.get().execute("UPDATE cases SET reviewed_at=NULL WHERE id=?", (case_id,))
