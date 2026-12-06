"""Workflow orchestrator: calls the AI model API with redacted text, validates the response,
runs the Policy check, and routes the case (FR-02..FR-06, NFR-03, NFR-05, NFR-07, NFR-10)."""
from __future__ import annotations

import json
import re

from . import ai_client, alerts, audit, clock, config, db, policy, status


class InvalidSuggestion(ValueError):
    pass


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def render_work_order(wo: dict) -> str:
    return (f"Unit: {wo['unit_id']}\nCategory: {wo['category']}\nUrgency: {wo['urgency']}\n"
            f"Problem: {wo['problem_summary']}\nAccess: {wo['access_notes']}\nVendor: {wo['vendor_type']}")


def word_count(text: str) -> int:
    return len(text.split())


def _decode(value, expected: type, field: str):
    """Models sometimes return a nested object or list as a JSON *string*. Accept that form,
    reject anything else with InvalidSuggestion (never crash)."""
    if value is None:
        return expected()
    if isinstance(value, str) and expected is not str:
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            if expected is list:            # a single bare string -> one-item list
                return [value]
            raise InvalidSuggestion(f"{field} is not valid JSON")
    if not isinstance(value, expected):
        raise InvalidSuggestion(f"{field} has the wrong type ({type(value).__name__})")
    return value


def validate_suggestion(raw: dict, unit_id: str, message: str) -> dict:
    """Turn raw model output into a trusted suggestion, or raise InvalidSuggestion."""
    if not isinstance(raw, dict):
        raise InvalidSuggestion("response is not an object")
    raw = dict(raw)
    for field in ("supporting_excerpts", "missing_info", "clarifying_questions"):
        raw[field] = _decode(raw.get(field), list, field)
    # Prompt v1.1 uses flat problem_summary/access_notes fields; the older nested work_order is still accepted.
    flat_summary = raw.get("problem_summary")
    if isinstance(flat_summary, str) and flat_summary.strip():
        raw["work_order"] = {"problem_summary": flat_summary, "access_notes": raw.get("access_notes") or ""}
    else:
        raw["work_order"] = _decode(raw.get("work_order"), dict, "work_order")
    cat, urg = raw.get("category"), raw.get("urgency")
    if cat not in config.CATEGORIES:
        raise InvalidSuggestion(f"unknown category {cat!r}")
    if urg not in config.URGENCIES:
        raise InvalidSuggestion(f"unknown urgency {urg!r}")
    rationale = (raw.get("urgency_rationale") or "").strip()
    if not rationale:
        raise InvalidSuggestion("missing urgency rationale")
    rationale = re.split(r"(?<=[.!?])\s+", rationale)[0]          # one sentence (FR-03)

    # NFR-03 source traceability: every excerpt must appear in the tenant's message.
    excerpts = [e.strip() for e in (raw.get("supporting_excerpts") or []) if isinstance(e, str) and e.strip()]
    if not excerpts:
        raise InvalidSuggestion("no supporting excerpts")
    msg_n = _norm(message)
    bad = [e for e in excerpts if _norm(e.strip("\"'“”")) not in msg_n]
    if bad:
        raise InvalidSuggestion(f"untraceable excerpt(s): {bad}")

    allowed_missing = {"location", "start_time", "severity", "entry_permission"}
    missing = [m for m in (raw.get("missing_info") or []) if m in allowed_missing]
    questions = [q.strip() for q in (raw.get("clarifying_questions") or []) if isinstance(q, str) and q.strip()]
    questions = questions[: config.MAX_CLARIFYING_QUESTIONS] if missing else []   # FR-05 / NFR-05

    wo_raw = raw.get("work_order") or {}
    summary = (wo_raw.get("problem_summary") or "").strip()
    if not summary:
        raise InvalidSuggestion("work order has no problem summary")
    work_order = {
        "unit_id": unit_id,
        "category": cat,
        "urgency": urg,
        "problem_summary": summary,
        "access_notes": (wo_raw.get("access_notes") or "Entry permission not yet confirmed with tenant.").strip(),
        "vendor_type": config.VENDOR_TYPES[cat],
    }
    if word_count(render_work_order(work_order)) > config.MAX_WORK_ORDER_WORDS:   # NFR-05
        raise InvalidSuggestion("work order exceeds 120 words")

    try:
        confidence = max(0.0, min(1.0, float(raw.get("confidence", 0.5))))
    except (TypeError, ValueError):
        confidence = 0.5
    return {
        "category": cat,
        "urgency": urg,
        "urgency_rationale": rationale,
        "confidence": confidence,
        "supporting_excerpts": excerpts[:3],
        "missing_info": missing,
        "clarifying_questions": questions,
        "work_order": work_order,
    }


def _log_prompt(case_id, client, prompt, response, latency_ms, ok):
    db.get().execute(
        "INSERT INTO prompt_log(case_id, at, provider, model_version, prompt_version, prompt, response, latency_ms, ok) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (case_id, clock.iso(), client.provider, client.model_version, ai_client.PROMPT_VERSION,
         prompt, response, latency_ms, 1 if ok else 0),
    )


def ai_input_text(case: dict) -> str:
    """Redacted message plus any tenant answers to clarifying questions."""
    replies = db.get().execute("SELECT message FROM tenant_replies WHERE case_id=? ORDER BY id", (case["id"],)).fetchall()
    text = case["message"]
    for r in replies:
        text += f"\n\nTenant follow-up: {r['message']}"
    return text


def get_suggestion(client, case_id: int | None, unit_id: str, text: str) -> tuple[dict | None, str | None]:
    """Call the AI, validate, retry once on an invalid response. Returns (suggestion, error)."""
    prompt = ai_client.SYSTEM_PROMPT + "\n\n---\n" + ai_client.build_user_prompt(unit_id, text)
    last_error = None
    for attempt in (1, 2):
        try:
            raw, ms = ai_client.timed(client.suggest, unit_id, text)
        except ai_client.AIUnavailable as e:
            _log_prompt(case_id, client, prompt, f"UNAVAILABLE: {e}", None, False)
            return None, f"AI unavailable: {e}"
        except Exception as e:  # malformed output from the SDK side
            _log_prompt(case_id, client, prompt, f"ERROR: {e}", None, False)
            last_error = f"invalid AI response: {e}"
            continue
        try:
            try:
                sugg = validate_suggestion(raw, unit_id, text)
            except InvalidSuggestion:
                raise
            except Exception as e:  # any unexpected shape is an invalid response, never a crash
                raise InvalidSuggestion(f"unexpected response shape: {e!r}") from e
            _log_prompt(case_id, client, prompt, ai_client.dumps(raw), ms, True)
            sugg["latency_ms"] = ms
            return sugg, None
        except InvalidSuggestion as e:
            _log_prompt(case_id, client, prompt, ai_client.dumps(raw), ms, False)
            last_error = f"invalid AI response (attempt {attempt}): {e}"
    return None, last_error


def process_case(case_id: int, client=None) -> dict:
    """Run the AI + Policy check for a Received (or re-opened) case and route it."""
    client = client or ai_client.get_client()
    conn = db.get()
    case = db.row_to_case(conn.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone())
    text = ai_input_text(case)

    sugg, error = get_suggestion(client, case_id, case["unit_id"], text)
    now = clock.iso()

    if sugg is not None:
        sugg.update({
            "model_version": client.model_version,      # NFR-07
            "prompt_version": ai_client.PROMPT_VERSION,
            "provider": client.provider,
            "generated_at": now,
        })
        conn.execute("UPDATE cases SET ai_suggestion=?, review_label=?, updated_at=? WHERE id=?",
                     (json.dumps(sugg), config.LABEL_UNREVIEWED, now, case_id))
        audit.record(case_id, "system", "ai_suggestion", None, sugg)
        status.transition(case_id, status.AI_SUGGESTED, "system")
    else:
        # NFR-10 fallback: the case is already in the queue as Received; label it for manual triage.
        conn.execute("UPDATE cases SET ai_suggestion=NULL, review_label=?, updated_at=? WHERE id=?",
                     (config.LABEL_UNCLASSIFIED, now, case_id))
        audit.record(case_id, "system", "ai_unclassified", None, None, error)

    decision = policy.decide(sugg, text)
    conn.execute("UPDATE cases SET priority_review=? WHERE id=?", (1 if decision["priority_review"] else 0, case_id))
    if decision["escalate"]:
        reason = "; ".join(decision["reasons"])
        if decision["disagreement"]:
            reason += " (AI and keyword rule disagree — escalated per rule 1)"
        conn.execute("UPDATE cases SET escalated=1, escalation_reason=? WHERE id=?", (reason, case_id))
        status.transition(case_id, status.ESCALATED, "system", reason)
        alerts.create(case_id, "emergency", ["coordinator", "manager"],
                      f"EMERGENCY: case #{case_id}, unit {case['unit_id']} — {reason}")
    audit.record(case_id, "system", "policy_check", None, decision)
    return {"suggestion": sugg, "error": error, "policy": decision}