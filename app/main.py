"""HTTP API + static UI. Run with:  uvicorn app.main:app --reload"""
from __future__ import annotations

import asyncio
import contextlib
import os
from pathlib import Path

from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import (ai_client, alerts, audit, auth, clock, config, db, intake, notifications, orchestrator, sla,
               status, workbench)

STATIC = Path(__file__).parent.parent / "static"
DEMO_MODE = os.environ.get("MI_DEMO", "1") == "1"
_state = {"ai_outage": False}


def current_client():
    if _state["ai_outage"]:
        return ai_client.MockClient(fail=True)
    return ai_client.get_client()


def run_pipeline(case_id: int) -> None:
    """Background step: AI + Policy check. The case is already queued before this runs (NFR-10)."""
    try:
        orchestrator.process_case(case_id, current_client())
    except Exception as e:  # never lose a request because of a pipeline bug
        audit.record(case_id, "system", "pipeline_error", None, None, repr(e))


async def _sla_loop():
    while True:
        with contextlib.suppress(Exception):
            await asyncio.to_thread(sla.check_overdue)
        await asyncio.sleep(config.SLA_CHECK_INTERVAL)


@contextlib.asynccontextmanager
async def lifespan(_app):
    auth.seed_users()
    task = asyncio.create_task(_sla_loop())
    yield
    task.cancel()


app = FastAPI(title="AI-Supported Maintenance Request Intake", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


# ---------------------------------------------------------------- auth helpers (NFR-02)
def require_user(authorization: str | None = Header(default=None)) -> dict:
    token = authorization.removeprefix("Bearer ").strip() if authorization else None
    user = auth.user_for_token(token)
    if user is None or user["role"] not in ("coordinator", "manager"):
        raise HTTPException(401, "Login required (coordinator or manager)")
    return user


def require_manager(user: dict = Depends(require_user)) -> dict:
    if user["role"] != "manager":
        raise HTTPException(403, "Property manager role required")
    return user


def _wrap(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except KeyError:
        raise HTTPException(404, "Case not found")
    except (workbench.WorkbenchError, status.TransitionError, intake.IntakeError) as e:
        raise HTTPException(400, str(e))
    except notifications.NotApproved as e:
        raise HTTPException(403, str(e))


# ---------------------------------------------------------------- pages
@app.get("/", include_in_schema=False)
def tenant_page():
    return FileResponse(STATIC / "tenant.html")


@app.get("/staff", include_in_schema=False)
def staff_page():
    return FileResponse(STATIC / "staff.html")


# ---------------------------------------------------------------- tenant-facing (FR-01)
@app.post("/api/requests", status_code=201)
async def submit_request(
    background: BackgroundTasks,
    unit_id: str = Form(""), message: str = Form(""), channel: str = Form(""), submitted_at: str = Form(""),
    tenant_name: str = Form(""), tenant_phone: str = Form(""), tenant_email: str = Form(""),
    photo: UploadFile | None = File(None),
):
    photo_tuple = None
    if photo is not None and photo.filename:
        data = await photo.read()
        if len(data) > 10 * 1024 * 1024:
            raise HTTPException(400, "Photo must be under 10 MB")
        photo_tuple = (photo.filename, photo.content_type or "application/octet-stream", data)
    payload = dict(unit_id=unit_id, message=message, channel=channel, submitted_at=submitted_at,
                   tenant_name=tenant_name, tenant_phone=tenant_phone, tenant_email=tenant_email)
    case_id = _wrap(intake.create_case, payload, photo_tuple)
    background.add_task(run_pipeline, case_id)
    return {"request_id": case_id, "status": status.RECEIVED,
            "message": "Thanks — your request was received. Our team will review it."}


@app.get("/api/requests/{case_id}/status")
def request_status(case_id: int, unit_id: str):
    row = db.get().execute("SELECT id, unit_id, status FROM cases WHERE id=?", (case_id,)).fetchone()
    if row is None or row["unit_id"].lower() != unit_id.strip().lower():
        raise HTTPException(404, "No request with that number for that unit")
    msgs = db.get().execute(
        "SELECT at, kind, body FROM outbox WHERE case_id=? AND recipient_type='tenant' AND delivered=1 ORDER BY id",
        (case_id,)).fetchall()
    return {"request_id": case_id, "status": row["status"], "messages": [dict(m) for m in msgs]}


@app.post("/api/requests/{case_id}/reply")
def tenant_reply(case_id: int, background: BackgroundTasks, unit_id: str = Form(""), message: str = Form("")):
    row = db.get().execute("SELECT unit_id FROM cases WHERE id=?", (case_id,)).fetchone()
    if row is None or row["unit_id"].lower() != unit_id.strip().lower():
        raise HTTPException(404, "No request with that number for that unit")
    _wrap(workbench.add_tenant_reply, case_id, message)
    background.add_task(run_pipeline, case_id)
    return {"ok": True}


# ---------------------------------------------------------------- staff auth
class LoginBody(BaseModel):
    username: str
    password: str


@app.post("/api/login")
def login(body: LoginBody):
    token = auth.login(body.username, body.password)
    if not token:
        raise HTTPException(401, "Invalid username or password")
    return {"token": token, "user": auth.user_for_token(token)}


@app.post("/api/logout")
def logout(authorization: str | None = Header(default=None)):
    if authorization:
        auth.logout(authorization.removeprefix("Bearer ").strip())
    return {"ok": True}


@app.get("/api/me")
def me(user: dict = Depends(require_user)):
    return user


# ---------------------------------------------------------------- queue (FR-07, FR-10, FR-11)
def _case_view(case: dict) -> dict:
    case["overdue"] = sla.is_overdue(case)
    case["review_deadline"] = sla.review_deadline(case).isoformat()
    case["effective_urgency"] = sla.effective_urgency(case)
    return case


def _sort_key(c: dict):
    return (0 if c["escalated"] and c["status"] == status.ESCALATED else 1,
            config.URGENCY_RANK.get(c["effective_urgency"], 1),
            0 if c["priority_review"] else 1,
            c["submitted_at"])


@app.get("/api/queue")
def queue(view: str = "coordinator", user: dict = Depends(require_user)):
    conn = db.get()
    if view == "closed":
        rows = conn.execute("SELECT * FROM cases WHERE status IN (?,?) ORDER BY updated_at DESC LIMIT 200",
                            (status.CLOSED, status.DISPATCHED)).fetchall()
    elif view == "manager":
        rows = conn.execute("SELECT * FROM cases WHERE status NOT IN (?,?,?) AND (needs_manager=1 OR status=?)",
                            (status.CLOSED, status.DISPATCHED, status.APPROVED, status.ESCALATED)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM cases WHERE status NOT IN (?,?)", (status.CLOSED, status.DISPATCHED)).fetchall()
    cases = [_case_view(db.row_to_case(r)) for r in rows]
    if view != "closed":
        cases.sort(key=_sort_key)
    for c in cases:
        c.pop("final_decision", None)
    return cases


@app.get("/api/cases/{case_id}")
def case_detail(case_id: int, user: dict = Depends(require_user)):
    conn = db.get()
    case = db.row_to_case(conn.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone())
    if case is None:
        raise HTTPException(404, "Case not found")
    contact = conn.execute("SELECT name, phone, email FROM tenant_contacts WHERE case_id=?", (case_id,)).fetchone()
    replies = conn.execute("SELECT at, message FROM tenant_replies WHERE case_id=? ORDER BY id", (case_id,)).fetchall()
    out = conn.execute("SELECT * FROM outbox WHERE case_id=? ORDER BY id", (case_id,)).fetchall()
    return {
        "case": _case_view(case),
        "contact": dict(contact) if contact else None,
        "replies": [dict(r) for r in replies],
        "audit": audit.for_case(case_id),
        "outbox": [dict(o) for o in out],
        "cost_threshold": config.COST_THRESHOLD,
    }


@app.get("/api/cases/{case_id}/photo")
def case_photo(case_id: int, user: dict = Depends(require_user)):
    row = db.get().execute("SELECT * FROM attachments WHERE case_id=? ORDER BY id LIMIT 1", (case_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "No photo")
    return Response(row["data"], media_type=row["content_type"])


class ApproveBody(BaseModel):
    edits: dict | None = None
    estimated_cost: float | None = None
    reason: str | None = None


class ReasonBody(BaseModel):
    reason: str | None = None


class QuestionsBody(BaseModel):
    questions: list[str]


@app.post("/api/cases/{case_id}/approve")
def approve(case_id: int, body: ApproveBody, user: dict = Depends(require_user)):
    return _wrap(workbench.approve, case_id, user, body.edits, body.estimated_cost, body.reason)


@app.post("/api/cases/{case_id}/reject")
def reject(case_id: int, body: ReasonBody, user: dict = Depends(require_user)):
    _wrap(workbench.reject, case_id, user, body.reason)
    return {"ok": True}


@app.post("/api/cases/{case_id}/questions")
def questions(case_id: int, body: QuestionsBody, user: dict = Depends(require_user)):
    return _wrap(workbench.send_questions, case_id, user, body.questions)


@app.post("/api/cases/{case_id}/escalate")
def escalate(case_id: int, body: ReasonBody, user: dict = Depends(require_user)):
    _wrap(workbench.escalate, case_id, user, body.reason or "Escalated by reviewer")
    return {"ok": True}


@app.post("/api/cases/{case_id}/close")
def close(case_id: int, body: ReasonBody, user: dict = Depends(require_user)):
    _wrap(workbench.close, case_id, user, body.reason)
    return {"ok": True}


@app.post("/api/cases/{case_id}/retry")
def retry(case_id: int, user: dict = Depends(require_user)):
    return _wrap(workbench.retry_notification, case_id, user)


@app.post("/api/cases/{case_id}/manager-return")
def manager_return(case_id: int, body: ReasonBody, user: dict = Depends(require_manager)):
    _wrap(workbench.manager_return, case_id, user, body.reason)
    return {"ok": True}


@app.post("/api/cases/{case_id}/reprocess")
def reprocess(case_id: int, user: dict = Depends(require_user)):
    """Re-run the AI on an Unclassified case once the AI service is back."""
    row = db.get().execute("SELECT status, ai_suggestion FROM cases WHERE id=?", (case_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Case not found")
    if row["status"] not in (status.RECEIVED,) or row["ai_suggestion"]:
        raise HTTPException(400, "Only Unclassified cases in Received status can be re-run")
    return _wrap(orchestrator.process_case, case_id, current_client())


# ---------------------------------------------------------------- alerts, audit, outbox
@app.get("/api/alerts")
def get_alerts(user: dict = Depends(require_user)):
    return alerts.for_role(user["role"])


@app.post("/api/alerts/{alert_id}/ack")
def ack_alert(alert_id: int, user: dict = Depends(require_user)):
    alerts.acknowledge(alert_id)
    return {"ok": True}


@app.get("/api/audit")
def get_audit(user: dict = Depends(require_user)):
    return audit.all_entries()


@app.get("/api/outbox")
def get_outbox(user: dict = Depends(require_user)):
    return notifications.outbox()


@app.get("/api/prompt-log")
def get_prompt_log(user: dict = Depends(require_user)):
    rows = db.get().execute("SELECT * FROM prompt_log ORDER BY id DESC LIMIT 100").fetchall()
    return [dict(r) for r in rows]


@app.get("/api/config")
def get_config(user: dict = Depends(require_user)):
    probe = current_client()
    return {"provider": probe.provider, "model_version": probe.model_version,
            "prompt_version": ai_client.PROMPT_VERSION, "cost_threshold": config.COST_THRESHOLD,
            "deadlines": config.REVIEW_DEADLINES, "demo_mode": DEMO_MODE, "ai_outage": _state["ai_outage"],
            "notify_failure": notifications.simulate_failure, "clock": clock.iso()}


# ---------------------------------------------------------------- demo controls (for class demos)
class ToggleBody(BaseModel):
    on: bool


class AdvanceBody(BaseModel):
    minutes: float


def _demo_only():
    if not DEMO_MODE:
        raise HTTPException(404, "Demo controls are disabled")


@app.post("/api/demo/ai-outage")
def demo_ai_outage(body: ToggleBody, user: dict = Depends(require_user)):
    _demo_only()
    _state["ai_outage"] = body.on
    return {"ai_outage": body.on}


@app.post("/api/demo/notify-failure")
def demo_notify_failure(body: ToggleBody, user: dict = Depends(require_user)):
    _demo_only()
    notifications.simulate_failure = body.on
    return {"notify_failure": body.on}


@app.post("/api/demo/advance-clock")
def demo_advance(body: AdvanceBody, user: dict = Depends(require_user)):
    _demo_only()
    clock.advance(body.minutes * 60)
    fired = sla.check_overdue()
    return {"clock": clock.iso(), "overdue_alerts": fired}


@app.post("/api/demo/load-samples")
def demo_load(background: BackgroundTasks, count: int = 8, user: dict = Depends(require_user)):
    _demo_only()
    import json as _json
    data = _json.loads((Path(__file__).parent.parent / "data" / "synthetic_requests.json").read_text())
    import random
    picks = random.sample(data, min(count, len(data)))
    ids = []
    for item in picks:
        cid = intake.create_case({"unit_id": item["unit_id"], "message": item["message"], "channel": item["channel"],
                                  "submitted_at": clock.iso(), "tenant_name": item.get("tenant_name"),
                                  "tenant_phone": item.get("tenant_phone"), "tenant_email": item.get("tenant_email")})
        background.add_task(run_pipeline, cid)
        ids.append(cid)
    return {"created": ids}
