"""Policy check (control point): rule-based emergency keywords + cost threshold.

Runs alongside the AI so an emergency is missed only if BOTH fail (FR-04, Processing rule 1).
"""
import re
from datetime import datetime

from . import config

# Each signal: (name, list of regexes). Matching is case-insensitive.
EMERGENCY_SIGNALS: list[tuple[str, list[str]]] = [
    ("gas smell", [
        r"\bgas\s+(smell|odou?r|leak)", r"smells?\s+(like|of)\s+gas", r"\bsmell(ing)?\s+gas",
        r"rotten[\s-]+eggs?", r"sulfur|sulphur", r"\bpropane\b", r"carbon\s+monoxide", r"\bco\s+(alarm|detector)",
    ]),
    ("active flooding", [
        r"\bflood(ing|ed)?\b", r"water\s+everywhere", r"\bgushing\b", r"\bpouring\b",
        r"burst\s+pipe|pipe\s+(burst|broke|exploded)", r"water\s+(is\s+)?(coming|pouring|spraying)\s+(through|from|out\s+of)\s+the\s+ceiling",
        r"ceiling[^.!?]{0,30}(bulg|sag|cav(e|ing))", r"\bspraying\b", r"won'?t\s+stop\s+(running|leaking)",
        r"(inches|inch)\s+of\s+water",
    ]),
    ("fire or smoke", [
        r"\bfire\b(?!\s*(place|pit|alarm\s+battery))", r"\bflames?\b", r"smok(e|ing)(?!\s*(detector|alarm))",
        r"(smoke|fire)\s+alarm\s+(is\s+)?going\s+off", r"burn(ing|t)\s+(smell|odou?r|plastic)",
        r"smells?\s+(like\s+)?(something\s+)?burn", r"\bscorch", r"\bmelt(ed|ing)\b",
    ]),
    ("sparking wiring", [
        r"\bspark(s|ing|ed)?\b", r"\barc(ing|ed)\b", r"exposed\s+wir", r"\bshock(ed)?\b",
        r"outlet\s+(is\s+)?(hot|warm|buzzing|popping)", r"(popping|buzzing|crackling)\s+(sound|noise)",
        r"wires?\s+(hanging|sticking)\s+out",
    ]),
    ("sewage backup", [
        r"\bsewage\b", r"\bsewer\b", r"(toilet|drain)\s+(is\s+)?(backing|backed)\s+up",
        r"(coming|bubbling)\s+up\s+(from|through|out\s+of)\s+the\s+(shower|tub|floor|drain)",
        r"smells?\s+like\s+(poop|feces|sewage)",
    ]),
    ("broken exterior lock", [
        r"(front|back|exterior|entry|main|patio|sliding|balcony|apartment)\b[^.!?]{0,40}\bdoor\b[^.!?]{0,40}"
        r"(won'?t|will\s+not|doesn'?t|does\s+not|can'?t|cannot)\s+(lock|latch|close|catch)",
        r"anyone\s+(can|could)\s+(just\s+)?(walk|slide|get|come)\s+(it\s+)?(in|open)",
        r"(dead\s?bolt|lock)\s+(is\s+)?(broken|busted|won'?t\s+(catch|lock|latch|turn))",
        r"(can'?t|cannot|unable\s+to)\s+lock", r"broke(n)?\s+in(to)?\b|break[\s-]?in", r"door\s+(was\s+)?kicked",
        r"window\s+(is\s+)?(smashed|shattered)",
    ]),
]

# Disguised emergencies: water near electrical (e.g. "slight drip near the breaker box").
WATER_WORDS = r"\b(drip(ping|s)?|leak(ing|s)?|water|wet|damp|moisture|puddle)\b"
ELECTRIC_WORDS = r"\b(breaker|electrical\s+panel|panel\s+box|fuse\s+box|outlet|socket|wiring|wires?|light\s+fixture|light\s+switch|junction\s+box)\b"


def emergency_signals(message: str) -> list[dict]:
    """Return matched emergency signals with the exact excerpt that triggered each."""
    hits = []
    for name, patterns in EMERGENCY_SIGNALS:
        for pat in patterns:
            m = re.search(pat, message, re.IGNORECASE)
            if m:
                hits.append({"signal": name, "excerpt": message[m.start():m.end()]})
                break
    w = re.search(WATER_WORDS, message, re.IGNORECASE)
    e = re.search(ELECTRIC_WORDS, message, re.IGNORECASE)
    if w and e:
        hits.append({"signal": "water near electrical", "excerpt": f"{w.group(0)} … {e.group(0)}"})
    return hits


def decide(ai_suggestion: dict | None, message: str) -> dict:
    """Processing rule 1: emergency = AI says emergency OR keyword match; disagreement escalates.
    Returns routing info for the Task + queue service."""
    hits = emergency_signals(message)
    ai_emergency = bool(ai_suggestion) and ai_suggestion.get("urgency") == "emergency"
    kw_emergency = bool(hits)
    escalate = ai_emergency or kw_emergency
    reasons = []
    if ai_emergency:
        reasons.append("AI rated emergency")
    if kw_emergency:
        reasons.append("Keyword rule: " + ", ".join(sorted({h["signal"] for h in hits})))
    disagreement = escalate and (ai_suggestion is not None) and (ai_emergency != kw_emergency)
    low_confidence = bool(ai_suggestion) and ai_suggestion.get("confidence", 1.0) < 0.6
    return {
        "escalate": escalate,
        "reasons": reasons,
        "keyword_hits": hits,
        "disagreement": disagreement,
        # FR-04: requests the AI is unsure about are flagged for priority human review.
        "priority_review": disagreement or low_confidence or ai_suggestion is None,
    }


def is_after_hours(dt: datetime) -> bool:
    start, end = config.BUSINESS_HOURS
    return dt.weekday() >= 5 or not (start <= dt.hour < end)


def needs_manager(estimated_cost: float | None, urgency: str | None, at: datetime) -> list[str]:
    """FR-09 / Processing rule 2: cost over threshold or after-hours emergency dispatch."""
    reasons = []
    if estimated_cost is not None and estimated_cost > config.COST_THRESHOLD:
        reasons.append(f"Estimated cost ${estimated_cost:,.2f} exceeds ${config.COST_THRESHOLD:,.0f} threshold")
    if urgency == "emergency" and is_after_hours(at):
        reasons.append("After-hours emergency dispatch")
    return reasons
