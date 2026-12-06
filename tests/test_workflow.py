"""Day 3: human workbench, approval gate, manager routing, SLA monitor and the HTTP API
(FR-01 via API, FR-07..FR-11, NFR-02/04/09/10)."""
from datetime import datetime

import pytest

from app import ai_client, alerts, audit, clock, config, db, notifications, orchestrator, policy, sla, status, workbench
from conftest import DATA, get_case, login, new_case


def test_FR01_all_40_synthetic_requests_recorded_with_required_fields(api):
    for item in DATA:
        r = api.post("/api/requests", data={
            "unit_id": item["unit_id"], "message": item["message"], "channel": item["channel"],
            "submitted_at": clock.iso(), "tenant_name": item["tenant_name"]})
        assert r.status_code == 201, r.text
    rows = db.get().execute("SELECT * FROM cases").fetchall()
    assert len(rows) == 40
    for row in rows:
        assert row["unit_id"] and row["message"] and row["channel"] and row["submitted_at"] and row["status"]


@pytest.mark.parametrize("missing", ["unit_id", "message", "channel", "submitted_at"])
def test_FR01_incomplete_submissions_rejected_with_error(api, missing):
    data = {"unit_id": "A-1", "message": "Sink is leaking", "channel": "web", "submitted_at": clock.iso()}
    data.pop(missing)
    r = api.post("/api/requests", data=data)
    assert r.status_code == 400 and missing in r.json()["detail"]
    assert db.get().execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 0


def test_FR01_photo_is_stored_but_not_sent_to_ai(api):
    r = api.post("/api/requests", data={"unit_id": "A-1", "message": "Crack in the wall", "channel": "web",
                                        "submitted_at": clock.iso()},
                 files={"photo": ("crack.jpg", b"\xff\xd8fakejpeg", "image/jpeg")})
    cid = r.json()["request_id"]
    assert get_case(cid)["has_photo"]
    assert db.get().execute("SELECT data FROM attachments WHERE case_id=?", (cid,)).fetchone()[0] == b"\xff\xd8fakejpeg"
    prompt = db.get().execute("SELECT prompt FROM prompt_log WHERE case_id=?", (cid,)).fetchone()[0]
    assert "crack.jpg" not in prompt


def test_FR07_nothing_is_sent_by_processing_alone():
    for d in DATA:
        new_case(d["message"])
    assert notifications.outbox() == []


def test_FR07_unapproved_sends_fail():
    cid = new_case("Toilet seat is loose.")
    with pytest.raises(notifications.NotApproved):
        notifications.send(cid, "vendor", "Plumber", "work_order", "x", None)
    sys_entry = audit.record(cid, "system", "approve", None, None)          # forged 'system' approval
    with pytest.raises(notifications.NotApproved):
        notifications.send(cid, "vendor", "Plumber", "work_order", "x", sys_entry)
    other = new_case("Ants in the kitchen.")
    other_appr = audit.record(other, "coordinator", "approve", None, None)  # approval for another case
    with pytest.raises(notifications.NotApproved):
        notifications.send(cid, "vendor", "Plumber", "work_order", "x", other_appr)
    assert notifications.outbox() == []


def test_FR07_NFR09_every_sent_item_has_a_human_approver(coordinator):
    for d in DATA[22:30]:
        workbench.approve(new_case(d["message"]), coordinator, estimated_cost=100)
    out = notifications.outbox()
    assert out
    for o in out:
        entry = db.get().execute("SELECT * FROM audit_log WHERE id=?", (o["approval_audit_id"],)).fetchone()
        assert entry["user_id"] in ("coordinator", "manager") and entry["case_id"] == o["case_id"]


def test_FR07_queue_sorted_by_urgency(api):
    h = login(api)
    for msg in ["Toilet seat is loose.", "No heat since last night.", "Gas smell in the kitchen!"]:
        new_case(msg)
    q = api.get("/api/queue", headers=h).json()
    assert [c["effective_urgency"] for c in q] == ["emergency", "urgent", "routine"]


def test_FR08_edit_records_ai_original_human_final_user_and_time(coordinator):
    cid = new_case("Fridge is not cooling since this morning.")
    ai_cat = get_case(cid)["ai_suggestion"]["category"]
    workbench.approve(cid, coordinator, edits={"category": "appliance"}, estimated_cost=150, reason="It's the fridge")
    edit = [e for e in audit.for_case(cid) if e["action"] == "edit"][0]
    assert f'"category": "{ai_cat}"' in edit["before_value"]
    assert '"category": "appliance"' in edit["after_value"]
    assert edit["user_id"] == "coordinator" and edit["at"] and edit["reason"] == "It's the fridge"
    assert get_case(cid)["ai_suggestion"]["category"] == ai_cat      # original never overwritten


def test_FR08_reject_records_reason(coordinator):
    cid = new_case("Toilet seat is loose.")
    workbench.reject(cid, coordinator, "Duplicate of #12")
    e = [x for x in audit.for_case(cid) if x["action"] == "reject"][0]
    assert e["reason"] == "Duplicate of #12" and e["before_value"]
    assert get_case(cid)["status"] == status.CLOSED


def test_FR09_over_threshold_goes_to_manager_under_does_not(coordinator, manager, monkeypatch):
    monkeypatch.setattr(policy, "is_after_hours", lambda dt: False)
    over = new_case("The furnace makes a loud banging noise and shuts off.")
    under = new_case("Dryer takes two cycles to dry clothes.")
    r = workbench.approve(over, coordinator, estimated_cost=750)
    assert r["routed_to_manager"] and get_case(over)["owner"] == "manager"
    assert get_case(over)["status"] != status.DISPATCHED
    with pytest.raises(workbench.WorkbenchError):
        workbench.approve(over, coordinator, estimated_cost=750)       # coordinator can't bypass
    workbench.approve(under, coordinator, estimated_cost=120)
    assert get_case(under)["status"] == status.DISPATCHED
    workbench.approve(over, manager)
    assert get_case(over)["status"] == status.DISPATCHED
    assert any(e["action"] == "manager_approve" for e in audit.for_case(over))


def test_FR09_threshold_is_configurable(coordinator, monkeypatch):
    monkeypatch.setattr(policy, "is_after_hours", lambda dt: False)
    monkeypatch.setattr(config, "COST_THRESHOLD", 100)
    cid = new_case("Dryer takes two cycles to dry clothes.")
    assert workbench.approve(cid, coordinator, estimated_cost=150)["routed_to_manager"]


def test_FR09_after_hours_emergency_goes_to_manager(coordinator, monkeypatch):
    monkeypatch.setattr(policy, "is_after_hours", lambda dt: True)
    cid = new_case("Water is pouring from the ceiling and flooding the kitchen.")
    assert workbench.approve(cid, coordinator, estimated_cost=50)["routed_to_manager"]
    assert policy.is_after_hours.__name__  # sanity
    assert policy.needs_manager(50, "routine", datetime(2026, 12, 5, 23, 0)) == []


def test_FR09_after_hours_definition():
    assert policy.is_after_hours(datetime(2026, 12, 3, 23, 0))      # Thu 11 pm
    assert policy.is_after_hours(datetime(2026, 12, 5, 12, 0))      # Saturday
    assert not policy.is_after_hours(datetime(2026, 12, 3, 10, 0))  # Thu 10 am


def test_FR10_five_requests_walk_full_workflow(coordinator):
    for i, d in enumerate([x for x in DATA if not x["is_emergency"]][:5]):
        cid = new_case(d["message"], unit=d["unit_id"])
        seen = [get_case(cid)["status"]]
        workbench.send_questions(cid, coordinator, ["Where in your home is the problem?"])
        seen.append(get_case(cid)["status"])
        workbench.add_tenant_reply(cid, "In the kitchen. Started yesterday. You can enter anytime.")
        orchestrator.process_case(cid, ai_client.MockClient())
        seen.append(get_case(cid)["status"])
        workbench.approve(cid, coordinator, estimated_cost=100)
        seen.append(get_case(cid)["status"])
        workbench.close(cid, coordinator)
        seen.append(get_case(cid)["status"])
        assert seen == [status.AI_SUGGESTED, status.AWAITING_TENANT, status.AI_SUGGESTED,
                        status.DISPATCHED, status.CLOSED], (d["id"], seen)
        changes = [(e["before_value"], e["after_value"]) for e in audit.for_case(cid) if e["action"] == "status_change"]
        assert (status.APPROVED, status.DISPATCHED) in changes          # passed through Approved


def test_FR10_illegal_transitions_blocked():
    cid = new_case("Toilet seat is loose.")
    with pytest.raises(status.TransitionError):
        status.transition(cid, status.DISPATCHED, "coordinator")
    status.transition(cid, status.CLOSED, "coordinator")
    with pytest.raises(status.TransitionError):
        status.transition(cid, status.APPROVED, "coordinator")


@pytest.mark.parametrize("message,urgency,minutes", [
    ("Gas smell in the kitchen!", "emergency", 15),
    ("No heat in the apartment since last night.", "urgent", 240),
    ("Toilet seat is loose.", "routine", 1440),
])
def test_FR11_overdue_alert_fires_only_after_deadline(message, urgency, minutes):
    cid = new_case(message)
    assert sla.effective_urgency(get_case(cid)) == urgency
    clock.advance((minutes - 1) * 60)
    assert cid not in sla.check_overdue()
    clock.advance(2 * 60)
    assert cid in sla.check_overdue()
    assert cid not in sla.check_overdue()            # alerts once
    assert any(a["case_id"] == cid and a["kind"] == "overdue" for a in alerts.for_role("manager"))


def test_FR11_reviewed_in_time_generates_no_alert(coordinator):
    cid = new_case("Gas smell in the kitchen!")
    clock.advance(5 * 60)
    workbench.approve(cid, coordinator, estimated_cost=0)
    clock.advance(60 * 60)
    assert sla.check_overdue() == []


def test_NFR02_queue_and_actions_require_login(api):
    cid = new_case("Toilet seat is loose.")
    assert api.get("/api/queue").status_code == 401
    assert api.post(f"/api/cases/{cid}/approve", json={}).status_code == 401
    assert api.post("/api/login", json={"username": "coordinator", "password": "nope"}).status_code == 401
    h = login(api)
    assert api.post(f"/api/cases/{cid}/approve", json={"estimated_cost": 10}, headers=h).status_code == 200
    appr = [e for e in audit.for_case(cid) if e["action"] == "approve"][0]
    assert appr["user_id"] == "coordinator"
    assert api.post(f"/api/cases/{cid}/manager-return", json={}, headers=h).status_code == 403


def test_NFR04_label_until_human_acts(coordinator):
    cid = new_case("Dryer takes two cycles to dry clothes.")
    assert get_case(cid)["review_label"] == config.LABEL_UNREVIEWED
    workbench.approve(cid, coordinator, estimated_cost=10)
    assert get_case(cid)["review_label"] == config.LABEL_REVIEWED


def test_NFR10_ai_down_request_still_queued_unclassified(api):
    from app import main
    main._state["ai_outage"] = True
    try:
        r = api.post("/api/requests", data={"unit_id": "A-1", "message": "Dryer takes two cycles.",
                                            "channel": "web", "submitted_at": clock.iso()})
        cid = r.json()["request_id"]
        c = get_case(cid)
        assert c["status"] == status.RECEIVED and c["review_label"] == config.LABEL_UNCLASSIFIED
        q = api.get("/api/queue", headers=login(api)).json()
        assert any(x["id"] == cid for x in q)
    finally:
        main._state["ai_outage"] = False


def test_manual_triage_of_unclassified_case(coordinator):
    cid = new_case("Toilet seat is loose.", client=ai_client.MockClient(fail=True))
    with pytest.raises(workbench.WorkbenchError):
        workbench.approve(cid, coordinator)                      # needs human-entered fields
    workbench.approve(cid, coordinator, edits={"category": "plumbing", "urgency": "routine",
                                               "problem_summary": "Loose toilet seat"}, estimated_cost=40)
    assert get_case(cid)["status"] == status.DISPATCHED


def test_notification_failure_keeps_approved_and_alerts(coordinator):
    cid = new_case("Dryer takes two cycles to dry clothes.")
    notifications.simulate_failure = True
    r = workbench.approve(cid, coordinator, estimated_cost=10)
    assert not r["dispatched"] and get_case(cid)["status"] == status.APPROVED
    assert any(a["kind"] == "notification_failed" for a in alerts.for_role("coordinator"))
    notifications.simulate_failure = False
    assert workbench.retry_notification(cid, coordinator)["dispatched"]
    assert get_case(cid)["status"] == status.DISPATCHED
