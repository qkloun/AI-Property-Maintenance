"""Checks the real Claude adapter without network access by faking the SDK response."""
from types import SimpleNamespace

import pytest

anthropic = pytest.importorskip("anthropic")

from app import ai_client, orchestrator  # noqa: E402


class FakeMessages:
    def __init__(self, payload):
        self.payload, self.calls = payload, []

    def create(self, **kw):
        self.calls.append(kw)
        block = SimpleNamespace(type="tool_use", name="submit_triage", input=self.payload)
        return SimpleNamespace(content=[block])


def make_client(monkeypatch, payload):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    c = ai_client.ClaudeClient(model="claude-haiku-5-5")
    c._client = SimpleNamespace(messages=FakeMessages(payload))
    return c


def test_claude_adapter_sends_only_unit_and_message_and_parses_tool_output(monkeypatch):
    msg = "Water is dripping near the outlet in the kitchen since this morning."
    payload = {
        "category": "electrical", "urgency": "emergency",
        "urgency_rationale": "Water near an outlet is a shock and fire risk.", "confidence": 0.9,
        "supporting_excerpts": ["dripping near the outlet"], "missing_info": ["entry_permission"],
        "clarifying_questions": ["May our team enter your home if you are not there?"],
        "work_order": {"problem_summary": "Water dripping near kitchen outlet.", "access_notes": "Not confirmed."},
    }
    c = make_client(monkeypatch, payload)
    raw = c.suggest("A-1", msg)
    sent = c._client.messages.calls[0]
    assert sent["tool_choice"] == {"type": "tool", "name": "submit_triage"}
    assert sent["messages"][0]["content"] == ai_client.build_user_prompt("A-1", msg)
    s = orchestrator.validate_suggestion(raw, "A-1", msg)
    assert s["category"] == "electrical" and s["work_order"]["vendor_type"] == "Electrician"


def test_claude_adapter_hallucinated_excerpt_is_rejected(monkeypatch):
    payload = {"category": "plumbing", "urgency": "routine", "urgency_rationale": "Minor.", "confidence": 0.8,
               "supporting_excerpts": ["the tenant said it is minor"], "missing_info": [], "clarifying_questions": [],
               "work_order": {"problem_summary": "Leak", "access_notes": ""}}
    c = make_client(monkeypatch, payload)
    with pytest.raises(orchestrator.InvalidSuggestion):
        orchestrator.validate_suggestion(c.suggest("A-1", "Sink leaks"), "A-1", "Sink leaks")


def test_work_order_returned_as_json_string_is_accepted(monkeypatch):
    """Seen in the first real Claude run: nested fields came back as JSON strings."""
    import json
    msg = "No heat in the apartment since last night."
    payload = {"category": "HVAC", "urgency": "urgent", "urgency_rationale": "No heat overnight.", "confidence": 0.9,
               "supporting_excerpts": json.dumps(["No heat in the apartment"]),
               "missing_info": json.dumps(["entry_permission"]),
               "clarifying_questions": json.dumps(["May our team enter your home if you are not there?"]),
               "work_order": json.dumps({"problem_summary": "No heat since last night.", "access_notes": "Unknown."})}
    c = make_client(monkeypatch, payload)
    s = orchestrator.validate_suggestion(c.suggest("A-1", msg), "A-1", msg)
    assert s["work_order"]["problem_summary"] == "No heat since last night."
    assert s["supporting_excerpts"] == ["No heat in the apartment"]


def test_malformed_work_order_becomes_unclassified_not_a_crash(monkeypatch):
    from conftest import get_case, new_case
    from app import config
    payload = {"category": "HVAC", "urgency": "urgent", "urgency_rationale": "x.", "confidence": 0.9,
               "supporting_excerpts": ["No heat"], "missing_info": [], "clarifying_questions": [],
               "work_order": "fix the heat please"}
    c = make_client(monkeypatch, payload)
    cid = new_case("No heat in the apartment since last night.", client=c)
    assert get_case(cid)["review_label"] == config.LABEL_UNCLASSIFIED
    assert len(c._client.messages.calls) == 2       # retried once


def test_prompt_v11_flat_work_order_fields(monkeypatch):
    msg = "The AC stopped working and it's 92 degrees in the unit."
    payload = {"category": "HVAC", "urgency": "urgent", "urgency_rationale": "No AC in 92 degree heat.",
               "confidence": 0.85, "supporting_excerpts": ["The AC stopped working"], "missing_info": ["location"],
               "clarifying_questions": ["Where in your home is the problem?"],
               "problem_summary": "AC not working; unit at 92 degrees.", "access_notes": "Not confirmed."}
    c = make_client(monkeypatch, payload)
    sent_schema = None
    s = orchestrator.validate_suggestion(c.suggest("A-1", msg), "A-1", msg)
    sent_schema = c._client.messages.calls[0]["tools"][0]["input_schema"]
    assert "problem_summary" in sent_schema["required"] and "work_order" not in sent_schema["properties"]
    assert s["work_order"]["problem_summary"] == "AC not working; unit at 92 degrees."
    assert s["work_order"]["vendor_type"] == "HVAC technician"