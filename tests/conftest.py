import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import auth, clock, config, db  # noqa: E402

try:  # added on day 3
    from app import notifications  # noqa: E402
except ImportError:
    notifications = None

DATA = json.loads((ROOT / "data" / "synthetic_requests.json").read_text())


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AI_PROVIDER", "mock")
    db.use(str(tmp_path / "test.db"))
    auth.seed_users()
    clock.reset()
    if notifications:
        notifications.simulate_failure = False
    yield
    clock.reset()
    if notifications:
        notifications.simulate_failure = False


@pytest.fixture
def coordinator():
    return {"username": "coordinator", "role": "coordinator"}


@pytest.fixture
def manager():
    return {"username": "manager", "role": "manager"}


@pytest.fixture
def api():
    from fastapi.testclient import TestClient
    from app import main
    main._state["ai_outage"] = False
    with TestClient(main.app) as c:
        yield c


def login(api, user="coordinator", pw="coord123"):
    r = api.post("/api/login", json={"username": user, "password": pw})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def new_case(message, unit="T-1", contact=None, client=None, process=True):
    from app import intake
    payload = {"unit_id": unit, "message": message, "channel": "web", "submitted_at": clock.iso()}
    payload.update(contact or {})
    cid = intake.create_case(payload)
    if process:
        from app import ai_client, orchestrator
        orchestrator.process_case(cid, client or ai_client.MockClient())
    return cid


def get_case(cid):
    return db.row_to_case(db.get().execute("SELECT * FROM cases WHERE id=?", (cid,)).fetchone())
