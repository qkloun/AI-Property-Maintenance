"""Day 2: AI suggestions, validation and the Policy check (FR-02..FR-06, NFR-01/03/05/07/08)."""
import pytest

from app import ai_client, alerts, config, db, orchestrator, status
from conftest import DATA, get_case, new_case


def test_FR02_FR03_FR05_FR06_NFR08_test_set_meets_release_gate():
    from scripts import run_eval
    result = run_eval.run("mock")
    assert run_eval.gate(result, None) == []
    assert result["category_match_pct"] >= 85
    assert result["emergencies_missed"] == []


def test_FR03_urgency_has_one_sentence_rationale_and_excerpt():
    cid = new_case("No heat in the apartment since last night.")
    s = get_case(cid)["ai_suggestion"]
    assert s["urgency"] in config.URGENCIES
    assert s["urgency_rationale"].count(".") <= 1 and s["urgency_rationale"]
    assert any(e.lower() in "no heat in the apartment since last night." for e in s["supporting_excerpts"])


def test_FR05_complete_messages_get_no_questions_vague_get_at_most_two():
    complete = [d for d in DATA if d["complete"]]
    vague = [d for d in DATA if d["vague"]]
    assert len(vague) == 10
    for d in complete:
        assert get_case(new_case(d["message"]))["ai_suggestion"]["clarifying_questions"] == []
    for d in vague:
        s = get_case(new_case(d["message"]))["ai_suggestion"]
        assert 1 <= len(s["clarifying_questions"]) <= 2
        assert s["missing_info"]


def test_FR06_draft_work_order_has_all_fields():
    for d in DATA[:15]:
        wo = get_case(new_case(d["message"], unit=d["unit_id"]))["ai_suggestion"]["work_order"]
        for f in ("unit_id", "category", "urgency", "problem_summary", "access_notes", "vendor_type"):
            assert wo.get(f), f
        assert wo["unit_id"] == d["unit_id"]


def test_FR04_all_emergencies_escalated_including_disguised():
    emergencies = [d for d in DATA if d["is_emergency"]]
    assert sum(d["disguised"] for d in emergencies) >= 3
    for d in emergencies:
        c = get_case(new_case(d["message"]))
        assert c["escalated"] and c["status"] == status.ESCALATED, d["id"]


def test_FR04_escalation_alerts_coordinator_and_manager_immediately():
    cid = new_case("There's a slight drip near the breaker box in the hallway closet.")
    a = [x for x in alerts.for_role("manager") if x["case_id"] == cid]
    assert a and a[0]["kind"] == "emergency"
    assert any(x["case_id"] == cid for x in alerts.for_role("coordinator"))
    assert a[0]["at"] == get_case(cid)["updated_at"]  # same instant (NFR-06: well under 60 s)


def test_FR04_disagreement_and_low_confidence_flagged_for_priority_review():
    c = get_case(new_case("Kind of a rotten egg smell by the stove since this morning."))
    assert c["escalated"] and c["priority_review"]            # keyword yes, AI no -> disagreement
    c2 = get_case(new_case("Please send someone, the thing in the kitchen is broken again."))
    assert c2["priority_review"] and not c2["escalated"]      # AI unsure (category other, low confidence)


def test_FR04_keyword_rule_escalates_even_when_ai_is_down():
    c = get_case(new_case("Water is flooding the laundry room!", client=ai_client.MockClient(fail=True)))
    assert c["escalated"] and c["status"] == status.ESCALATED and c["ai_suggestion"] is None


def test_FR04_routine_items_are_not_escalated():
    for msg in ["Smoke detector keeps chirping, needs a battery.", "Microwave light burned out.",
                "Closet door came off its track.", "Paint is peeling on the bathroom ceiling."]:
        assert not get_case(new_case(msg))["escalated"], msg


def test_NFR01_contact_info_never_reaches_the_model():
    contact = {"tenant_name": "Dana Reyes", "tenant_phone": "305-555-0101", "tenant_email": "dana@example.com"}
    new_case("Hi this is Dana Reyes, sink leaking, call 305-555-0101 or dana@example.com", contact=contact)
    prompt = db.get().execute("SELECT prompt FROM prompt_log").fetchone()[0]
    for v in ("Dana", "Reyes", "305-555-0101", "dana@example.com"):
        assert v not in prompt
    assert db.get().execute("SELECT name FROM tenant_contacts").fetchone()[0] == "Dana Reyes"


def test_NFR03_untraceable_excerpt_rejected():
    raw = ai_client.MockClient().suggest("A-1", "Sink is leaking")
    raw["supporting_excerpts"] = ["the stove is on fire"]
    with pytest.raises(orchestrator.InvalidSuggestion):
        orchestrator.validate_suggestion(raw, "A-1", "Sink is leaking")


def test_NFR03_every_suggestion_has_supporting_excerpt_from_message():
    for d in DATA:
        s = get_case(new_case(d["message"]))["ai_suggestion"]
        assert s["supporting_excerpts"]
        for e in s["supporting_excerpts"]:
            assert e.lower() in d["message"].lower()


def test_NFR05_long_work_order_rejected_and_questions_capped():
    raw = ai_client.MockClient().suggest("A-1", "Sink is leaking")
    raw["work_order"]["problem_summary"] = "word " * 130
    with pytest.raises(orchestrator.InvalidSuggestion):
        orchestrator.validate_suggestion(raw, "A-1", "Sink is leaking")
    raw = ai_client.MockClient().suggest("A-1", "Sink is leaking")
    raw["clarifying_questions"] = ["a?", "b?", "c?"]
    assert len(orchestrator.validate_suggestion(raw, "A-1", "Sink is leaking")["clarifying_questions"]) == 2


def test_NFR07_model_and_prompt_version_recorded():
    s = get_case(new_case("Toilet seat is loose."))["ai_suggestion"]
    assert s["model_version"] == "mock-rules-v1.0" and s["prompt_version"] == ai_client.PROMPT_VERSION


def test_invalid_ai_response_retried_once_then_unclassified():
    cid = new_case("Toilet seat is loose.", client=ai_client.MockClient(garbage=True))
    assert get_case(cid)["review_label"] == config.LABEL_UNCLASSIFIED
    assert db.get().execute("SELECT COUNT(*) FROM prompt_log WHERE case_id=?", (cid,)).fetchone()[0] == 2
