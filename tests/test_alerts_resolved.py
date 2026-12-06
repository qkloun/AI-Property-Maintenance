"""Alerts for a case disappear from the bell/strip once a human has decided the case."""
from app import alerts, notifications, status, workbench
from conftest import new_case


def test_emergency_alert_clears_when_case_is_decided(coordinator, monkeypatch):
    from app import policy
    monkeypatch.setattr(policy, "is_after_hours", lambda dt: False)
    cid = new_case("Water is flooding the kitchen floor!")
    assert any(a["case_id"] == cid and a["kind"] == "emergency" for a in alerts.for_role("coordinator"))
    workbench.approve(cid, coordinator, estimated_cost=100)
    assert not any(a["case_id"] == cid and a["kind"] == "emergency" for a in alerts.for_role("coordinator"))


def test_rejected_case_clears_its_alerts(coordinator):
    cid = new_case("Gas smell in the kitchen!")
    workbench.reject(cid, coordinator, "duplicate")
    assert not any(a["case_id"] == cid for a in alerts.for_role("manager"))


def test_notification_failure_alert_still_shows_while_approved(coordinator):
    cid = new_case("Dryer takes two cycles to dry clothes.")
    notifications.simulate_failure = True
    workbench.approve(cid, coordinator, estimated_cost=10)
    assert any(a["case_id"] == cid and a["kind"] == "notification_failed" for a in alerts.for_role("coordinator"))
