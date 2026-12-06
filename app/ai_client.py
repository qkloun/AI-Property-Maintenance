"""AI model API adapters.

Two interchangeable clients produce the same raw suggestion shape:
  * ClaudeClient  - calls the Anthropic Messages API with a forced tool call (structured JSON).
  * MockClient    - deterministic, offline, rule-based stand-in so the whole pipeline can be
                    demoed and tested without an API key. It is intentionally simpler than the
                    Policy check (it does NOT know about disguised emergencies), so the
                    two-check design is visible in demos.

Only the redacted message text and unit ID are ever passed in (NFR-01).
"""
from __future__ import annotations

import json
import re
import time

from . import config

# v1.1 (after first Claude eval runs): flat work-order fields instead of a nested object (model sometimes
# returned the nested object as invalid JSON text); stricter "severity" definition so complete messages get
# no questions; active leaks showing in a ceiling/wall are plumbing.
PROMPT_VERSION = "triage-prompt-v1.1"

SYSTEM_PROMPT = """You triage residential maintenance requests for a property management firm.
You only PROPOSE. A human coordinator approves, edits, or rejects everything you write.

Rules:
- category: exactly one of plumbing, electrical, HVAC, appliance, pest, structural, other.
  Water touching electrical parts is electrical. An active water leak is plumbing, even when it shows up
  in a ceiling or wall. Other door, window, lock, wall, ceiling, floor, roof and stair problems are structural.
- urgency: emergency = immediate danger to people or property (gas smell, active flooding, fire or smoke,
  sparking or water near wiring, sewage backup, broken exterior door lock, no way to secure the unit).
  urgent = needs a visit within a day (no heat, no hot water, no AC in heat, only toilet broken, fridge not cooling, contained leak).
  routine = everything else. If unsure between two levels, choose the more serious one and lower your confidence.
- urgency_rationale: ONE sentence that refers to the tenant's own words.
- supporting_excerpts: 1-3 short phrases copied EXACTLY, character for character, from the tenant message.
- missing_info: which of these the message does not state at all:
  location = where in the unit; start_time = when it started;
  severity = how big or bad the problem is now. Severity IS stated if the tenant describes size or extent at all
  (for example "small drip", "steady", "totally dead", "won't stop", "all over the floor");
  entry_permission = whether staff may enter.
  Do not list an item the tenant already answered, even partly.
- clarifying_questions: at most 2, only about items in missing_info, plain language (8th-grade reading level).
  If missing_info is empty, return an empty list. Safety concerns belong in the urgency rating, not in questions.
- problem_summary and access_notes: plain text for the work order. Together under 100 words.
  Never promise repair times, never mention costs, never invent facts not in the message.
- confidence: 0 to 1, how sure you are about category and urgency.
Call the submit_triage tool with your answer."""

TOOL_SCHEMA = {
    "name": "submit_triage",
    "description": "Submit the triage suggestion for one maintenance request.",
    "input_schema": {
        "type": "object",
        "properties": {
            "category": {"type": "string", "enum": config.CATEGORIES},
            "urgency": {"type": "string", "enum": config.URGENCIES},
            "urgency_rationale": {"type": "string"},
            "confidence": {"type": "number"},
            "supporting_excerpts": {"type": "array", "items": {"type": "string"}},
            "missing_info": {"type": "array", "items": {
                "type": "string", "enum": ["location", "start_time", "severity", "entry_permission"]}},
            "clarifying_questions": {"type": "array", "items": {"type": "string"}},
            "problem_summary": {"type": "string"},
            "access_notes": {"type": "string"},
        },
        "required": ["category", "urgency", "urgency_rationale", "confidence", "supporting_excerpts",
                     "missing_info", "clarifying_questions", "problem_summary", "access_notes"],
    },
}


def build_user_prompt(unit_id: str, message: str) -> str:
    return f"Unit ID: {unit_id}\nTenant message:\n\"\"\"\n{message}\n\"\"\""


class AIUnavailable(Exception):
    pass


class ClaudeClient:
    provider = "claude"

    def __init__(self, model: str | None = None):
        import anthropic  # imported lazily so the mock works without the SDK

        self.model = model or config.CLAUDE_MODEL
        self._anthropic = anthropic
        self._client = anthropic.Anthropic(timeout=config.AI_TIMEOUT_SECONDS, max_retries=0)

    @property
    def model_version(self) -> str:
        return self.model

    def suggest(self, unit_id: str, message: str) -> dict:
        try:
            resp = self._client.messages.create(
                model=self.model,
                max_tokens=1024,
                system=SYSTEM_PROMPT,
                tools=[TOOL_SCHEMA],
                tool_choice={"type": "tool", "name": "submit_triage"},
                messages=[{"role": "user", "content": build_user_prompt(unit_id, message)}],
            )
        except (self._anthropic.APIConnectionError, self._anthropic.APITimeoutError,
                self._anthropic.RateLimitError, self._anthropic.InternalServerError) as e:
            raise AIUnavailable(str(e)) from e
        except self._anthropic.APIStatusError as e:
            raise AIUnavailable(f"API error {e.status_code}") from e
        for block in resp.content:
            if block.type == "tool_use" and block.name == "submit_triage":
                return dict(block.input)
        raise ValueError("Model did not return a submit_triage tool call")


# ---------------------------------------------------------------------------
# Offline mock
# ---------------------------------------------------------------------------
_CATEGORY_CUES = {
    "plumbing": [r"\bleak", r"\bdrip", r"toilet", r"\bsink\b", r"faucet", r"\bdrain", r"\bpipes?\b", r"shower",
                 r"\btub\b", r"clog", r"water heater", r"hot water", r"sewage", r"flood", r"garbage disposal",
                 r"water pressure", r"running water"],
    "electrical": [r"outlet", r"breaker", r"\blights?\b", r"light switch", r"wiring", r"\bspark", r"\bpower\b",
                   r"\bfuse", r"electric", r"flicker", r"\bgfci\b"],
    "HVAC": [r"\bheat(ing|er)?\b", r"\bac\b", r"a/c", r"air condition", r"furnace", r"thermostat", r"\bvents?\b",
             r"cooling", r"\bhvac\b", r"blowing (warm|hot|cold) air"],
    "appliance": [r"fridge", r"refrigerator", r"dishwasher", r"washer", r"dryer", r"\boven\b", r"\bstove\b",
                  r"microwave", r"freezer", r"ice maker", r"\brange\b"],
    "pest": [r"roach", r"cockroach", r"\bmice\b", r"\bmouse\b", r"\brats?\b", r"\bants\b", r"bed ?bugs",
             r"termite", r"wasp", r"\bbees\b", r"droppings", r"\bpests?\b", r"spiders?"],
    "structural": [r"ceiling", r"\bwall\b", r"\bcrack", r"\bfloor(ing|boards?)?\b", r"\broof\b", r"\bwindow",
                   r"\bdoor\b", r"\bstairs?\b", r"railing", r"foundation", r"\block\b", r"deadbolt", r"cabinet",
                   r"drywall", r"\bhole\b"],
}
# The mock only knows obvious emergencies -- disguised ones are the Policy check's job.
_MOCK_EMERGENCY = [r"smell(s|ing)? (like )?gas", r"gas smell", r"\bflood", r"\bfire\b", r"\bsmoke\b(?! detector)",
                   r"\bsparks?\b|sparking", r"sewage", r"burst pipe", r"broke in|break-in"]
_MOCK_URGENT = [r"no heat", r"heat (is )?(not|isn't|won't)", r"no hot water", r"(ac|a/c|air condition\w*) (is )?(out|not|isn't|won't|stopped)",
                r"not cooling", r"isn't cooling", r"only toilet", r"leak", r"no power", r"(won't|doesn't|does not|will not) (work|turn on|start|flush)",
                r"stopped working", r"freezing"]

_LOCATION = r"\b(kitchen|bath(room)?|bedroom|living room|hallway|hall closet|closet|basement|balcony|patio|laundry|garage|dining|attic|stairwell|entry(way)?|under the sink|master|front door|back door|utility room)\b"
_START = r"\b(since|yesterday|today|tonight|this (morning|afternoon|evening|week)|last (night|week|month)|ago|started|began|for (the past |about )?(\d+|a|two|three|few) (hours?|days?|weeks?)|just now|right now|all day)\b"
_SEVERITY = r"\b(small|slight|slightly|tiny|minor|big|huge|bad|worse|getting worse|constant(ly)?|steady|completely|totally|entirely|a lot|every|all over|spreading|soaked|at all|won't stop|intermittent|sometimes|keeps)\b"
_ENTRY = r"\b(enter|entry is|come in|let (yourself|yourselves) in|(i'm|i am) home|permission|spare key|anytime|any time|ok to enter|okay to enter|can come by|available)\b"

_QUESTIONS = {
    "location": "Where in your home is the problem? For example, the kitchen or the bathroom.",
    "entry_permission": "May our maintenance team enter your home if you are not there?",
    "start_time": "When did you first notice this problem?",
    "severity": "How bad is the problem right now, and is it getting worse?",
}
_QUESTION_ORDER = ["location", "entry_permission", "start_time", "severity"]


def _phrase_around(message: str, m: re.Match, words: int = 3) -> str:
    """Return a short verbatim excerpt containing the match (a true substring of message)."""
    start, end = m.start(), m.end()
    left = message[:start].split(" ")
    right = message[end:].split(" ")
    lpart = " ".join(left[-words:]) if len(left) > 1 else left[-1]
    rpart = " ".join(right[:words]) if len(right) > 1 else right[0]
    excerpt = (lpart + message[start:end] + rpart).strip(" ,.;:!?\n")
    # Guarantee it is a real substring (it always is, by construction, but be defensive).
    return excerpt if excerpt in message else message[start:end]


class MockClient:
    provider = "mock"
    model_version = "mock-rules-v1.0"

    def __init__(self, fail: bool = False, garbage: bool = False):
        self.fail = fail          # simulate an outage (NFR-10 testing)
        self.garbage = garbage    # simulate invalid model output (error-handling testing)

    def suggest(self, unit_id: str, message: str) -> dict:
        if self.fail:
            raise AIUnavailable("Simulated AI outage")
        if self.garbage:
            return {"category": "spaceship", "urgency": "whenever"}
        text = message.lower()

        scores, first_hit = {}, {}
        for cat, cues in _CATEGORY_CUES.items():
            for cue in cues:
                m = re.search(cue, message, re.IGNORECASE)
                if m:
                    scores[cat] = scores.get(cat, 0) + 1
                    first_hit.setdefault(cat, m)
        # Water-near-electrical is an electrical problem.
        if "electrical" in scores and "plumbing" in scores and re.search(r"breaker|outlet|panel|wiring|fuse", text):
            scores["electrical"] += 2
        if scores:
            category = max(scores, key=lambda c: (scores[c], -config.CATEGORIES.index(c)))
            total = sum(scores.values())
            confidence = round(min(0.95, 0.5 + 0.45 * scores[category] / total), 2)
        else:
            category, confidence = "other", 0.4

        excerpts = []
        if category in first_hit:
            excerpts.append(_phrase_around(message, first_hit[category]))

        urgency, rationale_hit = "routine", None
        for pat in _MOCK_EMERGENCY:
            m = re.search(pat, message, re.IGNORECASE)
            if m:
                urgency, rationale_hit = "emergency", m
                break
        if urgency == "routine":
            for pat in _MOCK_URGENT:
                m = re.search(pat, message, re.IGNORECASE)
                if m:
                    urgency, rationale_hit = "urgent", m
                    break
        if rationale_hit:
            ex = _phrase_around(message, rationale_hit)
            if ex not in excerpts:
                excerpts.append(ex)
            rationale = f'Rated {urgency} because the tenant wrote "{rationale_hit.group(0)}".'
        else:
            rationale = "Rated routine because the message describes no danger or loss of an essential service."
            if not excerpts:
                excerpts.append(" ".join(message.split()[:6]))

        missing = []
        if not re.search(_LOCATION, text):
            missing.append("location")
        if not re.search(_START, text):
            missing.append("start_time")
        if not re.search(_SEVERITY, text):
            missing.append("severity")
        if not re.search(_ENTRY, text):
            missing.append("entry_permission")
        questions = [_QUESTIONS[k] for k in _QUESTION_ORDER if k in missing][: config.MAX_CLARIFYING_QUESTIONS]

        first_sentence = re.split(r"(?<=[.!?])\s+", message.strip())[0]
        summary_words = first_sentence.split()
        summary = " ".join(summary_words[:35]) + ("…" if len(summary_words) > 35 else "")
        entry = re.search(r"[^.!?]*" + _ENTRY + r"[^.!?]*", message, re.IGNORECASE)
        access = entry.group(0).strip() if entry else "Entry permission not yet confirmed with tenant."

        return {
            "category": category,
            "urgency": urgency,
            "urgency_rationale": rationale,
            "confidence": confidence,
            "supporting_excerpts": excerpts[:3],
            "missing_info": missing,
            "clarifying_questions": questions,
            "work_order": {"problem_summary": f"Tenant reports: {summary}", "access_notes": access},
        }


def get_client():
    if config.AI_PROVIDER == "claude":
        return ClaudeClient()
    return MockClient()


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


def timed(fn, *args):
    t0 = time.perf_counter()
    out = fn(*args)
    return out, int((time.perf_counter() - t0) * 1000)