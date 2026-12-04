"""Day 1: Case + state store, Case intake service, status rules, audit record, auth
(FR-01, FR-10, NFR-01 intake side, NFR-02 accounts)."""
import pytest

from app import audit, auth, config, db, intake, status
from conftest import DATA, get_case, new_case


def _payload(**over):
    p = {"unit_id": "A-1", "message": "Sink is leaking", "channel": "web", "submitted_at": "2026-12-01T10:00:00"}
    p.update(over)
    return p


def test_FR01_all_40_synthetic_requests_recorded_as_received():
    for item in DATA:
        new_case(item["message"], unit=item["unit_id"], process=False)
    rows = db.get().execute("SELECT * FROM cases").fetchall()
    assert len(rows) == 40
    for row in rows:
        assert row["unit_id"] and row["message"] and row["channel"] and row["submitted_at"]
        assert row["status"] == status.RECEIVED


@pytest.mark.parametrize("missing", ["unit_id", "message", "channel", "submitted_at"])
def test_FR01_incomplete_requests_rejected(missing):
    p = _payload()
    p.pop(missing)
    with pytest.raises(intake.IntakeError, match=missing):
        intake.create_case(p)
    assert db.get().execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 0


def test_FR01_bad_channel_and_timestamp_rejected():
    with pytest.raises(intake.IntakeError):
        intake.create_case(_payload(channel="carrier pigeon"))
    with pytest.raises(intake.IntakeError):
        intake.create_case(_payload(submitted_at="yesterday-ish"))


def test_FR01_photo_stored():
    cid = intake.create_case(_payload(), photo=("leak.jpg", "image/jpeg", b"\xff\xd8abc"))
    assert get_case(cid)["has_photo"]
    assert db.get().execute("SELECT data FROM attachments WHERE case_id=?", (cid,)).fetchone()[0] == b"\xff\xd8abc"


def test_NFR01_contact_info_stored_separately_and_redacted_from_message():
    cid = intake.create_case(_payload(
        message="This is Dana Reyes, sink leaking. Call 305-555-0101 or dana@example.com",
        tenant_name="Dana Reyes", tenant_phone="305-555-0101", tenant_email="dana@example.com"))
    msg = get_case(cid)["message"]
    for v in ("Dana", "Reyes", "305-555-0101", "dana@example.com"):
        assert v not in msg
    contact = db.get().execute("SELECT * FROM tenant_contacts WHERE case_id=?", (cid,)).fetchone()
    assert contact["name"] == "Dana Reyes" and contact["email"] == "dana@example.com"


def test_FR10_allowed_path_and_blocked_transitions():
    cid = new_case("Toilet seat is loose.", process=False)
    for s in (status.AI_SUGGESTED, status.APPROVED, status.DISPATCHED, status.CLOSED):
        status.transition(cid, s, "coordinator")
        assert get_case(cid)["status"] == s
    with pytest.raises(status.TransitionError):
        status.transition(cid, status.APPROVED, "coordinator")
    cid2 = new_case("Ants in the kitchen.", process=False)
    with pytest.raises(status.TransitionError):
        status.transition(cid2, status.DISPATCHED, "coordinator")


def test_FR08_audit_entries_record_user_time_and_values():
    cid = new_case("Toilet seat is loose.", process=False)
    status.transition(cid, status.AI_SUGGESTED, "system")
    entries = audit.for_case(cid)
    assert entries[0]["action"] == "case_received"
    change = entries[-1]
    assert (change["user_id"], change["before_value"], change["after_value"]) == ("system", status.RECEIVED, status.AI_SUGGESTED)
    assert change["at"]


def test_NFR02_demo_accounts_and_login():
    assert auth.login("coordinator", "wrong") is None
    token = auth.login("manager", "manager123")
    assert auth.user_for_token(token)["role"] == "manager"
    auth.logout(token)
    assert auth.user_for_token(token) is None
    assert {u[2] for u in config.DEMO_USERS} == {"coordinator", "manager"}
