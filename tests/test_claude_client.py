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
