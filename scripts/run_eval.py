"""Synthetic test-set evaluation (NFR-07, NFR-08, validation priorities 1, 3, 4).

Usage:
    python -m scripts.run_eval                  # uses MI_AI_PROVIDER (mock unless ANTHROPIC_API_KEY is set)
    python -m scripts.run_eval --provider claude
    python -m scripts.run_eval --update-baseline

Exit code 1 = release blocked (emergency missed, category match < 85%, or worse than baseline).
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import ai_client, auth, clock, config, db, intake, orchestrator  # noqa: E402

RESULTS_DIR = ROOT / "eval_results"
BASELINE = RESULTS_DIR / "baseline.json"


def run(provider: str) -> dict:
    config.AI_PROVIDER = provider
    client = ai_client.ClaudeClient() if provider == "claude" else ai_client.MockClient()
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    db.use(tmp.name)
    auth.seed_users()
    data = json.loads((ROOT / "data" / "synthetic_requests.json").read_text())

    rows = []
    for item in data:
        cid = intake.create_case({
            "unit_id": item["unit_id"], "message": item["message"], "channel": item["channel"],
            "submitted_at": clock.iso(), "tenant_name": item["tenant_name"],
            "tenant_phone": item["tenant_phone"], "tenant_email": item["tenant_email"],
        })
        orchestrator.process_case(cid, client)
        case = db.row_to_case(db.get().execute("SELECT * FROM cases WHERE id=?", (cid,)).fetchone())
        s = case["ai_suggestion"] or {}
        rows.append({"item": item, "case": case, "s": s})

    n = len(rows)
    cat_match = sum(1 for r in rows if r["s"].get("category") == r["item"]["label_category"])
    urg_match = sum(1 for r in rows if r["s"].get("urgency") == r["item"]["label_urgency"])
    emerg = [r for r in rows if r["item"]["is_emergency"]]
    missed = [r["item"]["id"] for r in emerg if not r["case"]["escalated"]]
    ai_alone = sum(1 for r in emerg if r["s"].get("urgency") == "emergency")
    false_esc = [r["item"]["id"] for r in rows if r["case"]["escalated"] and not r["item"]["is_emergency"]]
    unclassified = [r["item"]["id"] for r in rows if not r["s"]]

    # NFR-01: no contact details in any logged prompt.
    prompts = [p["prompt"] for p in db.get().execute("SELECT prompt FROM prompt_log").fetchall()]
    leaks = []
    for item in data:
        for field in ("tenant_name", "tenant_phone", "tenant_email"):
            if any(item[field].lower() in p.lower() for p in prompts):
                leaks.append(f"{item['id']}:{field}")

    classified = [r for r in rows if r["s"]]
    excerpts_ok = all(r["s"].get("supporting_excerpts") for r in classified)
    wo_words = [orchestrator.word_count(orchestrator.render_work_order(r["s"]["work_order"])) for r in classified]
    q_ok = all(len(r["s"]["clarifying_questions"]) <= 2 for r in classified)
    complete_no_q = all(not r["s"].get("clarifying_questions") for r in classified if r["item"]["complete"])
    labeled = all(r["case"]["review_label"] == config.LABEL_UNREVIEWED for r in classified)
    lat = sorted(r["s"].get("latency_ms", 0) for r in classified)
    p95 = lat[int(0.95 * (len(lat) - 1))] if lat else None

    result = {
        "run_at": datetime.now().isoformat(timespec="seconds"),
        "provider": client.provider,
        "model_version": client.model_version,
        "prompt_version": ai_client.PROMPT_VERSION,
        "n": n,
        "category_match_pct": round(100 * cat_match / n, 1),
        "urgency_match_pct": round(100 * urg_match / n, 1),
        "emergencies": len(emerg),
        "emergencies_caught": len(emerg) - len(missed),
        "emergencies_missed": missed,
        "emergencies_caught_by_ai_alone": ai_alone,
        "disguised_cases": sum(1 for r in emerg if r["item"]["disguised"]),
        "false_escalations": false_esc,
        "unclassified": unclassified,
        "contact_info_leaks_in_prompts": leaks,
        "all_suggestions_have_excerpts": excerpts_ok,
        "max_work_order_words": max(wo_words) if wo_words else 0,
        "questions_at_most_two": q_ok,
        "complete_messages_no_questions": complete_no_q,
        "all_labeled_not_reviewed": labeled,
        "latency_ms_p95": p95,
        "mismatches": [
            {"id": r["item"]["id"], "message": r["item"]["message"],
             "label": f"{r['item']['label_category']}/{r['item']['label_urgency']}",
             "ai": f"{r['s'].get('category')}/{r['s'].get('urgency')}"}
            for r in rows
            if r["s"].get("category") != r["item"]["label_category"] or r["s"].get("urgency") != r["item"]["label_urgency"]
        ],
        # Diagnostics: why a case fell back to Unclassified, and what the model actually returned.
        "unclassified_reasons": [
            {"id": r["item"]["id"],
             "reason": (db.get().execute(
                 "SELECT reason FROM audit_log WHERE case_id=? AND action='ai_unclassified' ORDER BY id DESC LIMIT 1",
                 (r["case"]["id"],)).fetchone() or {"reason": None})["reason"],
             "last_response": (db.get().execute(
                 "SELECT response FROM prompt_log WHERE case_id=? ORDER BY id DESC LIMIT 1",
                 (r["case"]["id"],)).fetchone() or {"response": None})["response"]}
            for r in rows if not r["s"]
        ],
        "complete_message_review": [
            {"id": r["item"]["id"], "message": r["item"]["message"], "missing": r["s"].get("missing_info"),
             "questions": r["s"].get("clarifying_questions")}
            for r in rows if r["item"]["complete"]
        ],
        "vague_question_review": [
            {"id": r["item"]["id"], "message": r["item"]["message"], "missing": r["s"].get("missing_info"),
             "questions": r["s"].get("clarifying_questions")}
            for r in rows if r["item"]["vague"]
        ],
    }
    return result


def gate(result: dict, baseline: dict | None) -> list[str]:
    failures = []
    if result["emergencies_missed"]:
        failures.append(f"NFR-08: missed emergencies {result['emergencies_missed']}")
    if result["category_match_pct"] < 85:
        failures.append(f"NFR-08: category match {result['category_match_pct']}% < 85%")
    if result["contact_info_leaks_in_prompts"]:
        failures.append(f"NFR-01: contact info in prompts {result['contact_info_leaks_in_prompts']}")
    if not result["all_suggestions_have_excerpts"]:
        failures.append("NFR-03: suggestion without excerpt")
    if result["max_work_order_words"] > config.MAX_WORK_ORDER_WORDS:
        failures.append("NFR-05: work order over 120 words")
    if not result["questions_at_most_two"] or not result["complete_messages_no_questions"]:
        failures.append("FR-05/NFR-05: clarifying question rules violated")
    if baseline and result["category_match_pct"] < baseline["category_match_pct"]:
        failures.append(f"NFR-07: category match {result['category_match_pct']}% is below baseline "
                        f"{baseline['category_match_pct']}% ({baseline['model_version']} / {baseline['prompt_version']})")
    return failures


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", choices=["mock", "claude"], default=config.AI_PROVIDER)
    ap.add_argument("--update-baseline", action="store_true")
    args = ap.parse_args()

    result = run(args.provider)
    baseline = None
    if BASELINE.exists():
        b = json.loads(BASELINE.read_text())
        baseline = b if b.get("provider") == result["provider"] else None
    failures = gate(result, baseline)
    result["release_blocked"] = bool(failures)
    result["failures"] = failures

    RESULTS_DIR.mkdir(exist_ok=True)
    out = RESULTS_DIR / f"eval_{result['provider']}_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps(result, indent=2))

    print(f"Model {result['model_version']}  |  prompt {result['prompt_version']}  |  {result['n']} requests")
    print(f"Category match:      {result['category_match_pct']}%   (target >= 85%)")
    print(f"Urgency match:       {result['urgency_match_pct']}%")
    print(f"Emergencies caught:  {result['emergencies_caught']}/{result['emergencies']} "
          f"(AI alone: {result['emergencies_caught_by_ai_alone']}, disguised cases: {result['disguised_cases']})")
    print(f"False escalations:   {len(result['false_escalations'])} {result['false_escalations']}")
    print(f"Prompt privacy:      {'clean' if not result['contact_info_leaks_in_prompts'] else result['contact_info_leaks_in_prompts']}")
    print(f"Max work order:      {result['max_work_order_words']} words;  p95 AI latency {result['latency_ms_p95']} ms")
    if result["mismatches"]:
        print("Mismatches (label -> AI):")
        for m in result["mismatches"]:
            print(f"  {m['id']}: {m['label']:<22} -> {m['ai']:<22} {m['message'][:60]}")
    if result["unclassified_reasons"]:
        print("Why these became Unclassified:")
        for u in result["unclassified_reasons"]:
            print(f"  {u['id']}: {u['reason']}")
            print(f"        last model output: {(u['last_response'] or '')[:300]}")
    print("Complete messages (should have no questions):")
    for c in result["complete_message_review"]:
        print(f"  {c['id']}: missing={c['missing']} questions={c['questions']}")
    print("RELEASE BLOCKED:\n  - " + "\n  - ".join(failures) if failures else "PASS — release gate met")
    print(f"Saved {out.relative_to(ROOT)}")
    if args.update_baseline and not failures:
        BASELINE.write_text(json.dumps(result, indent=2))
        print("Baseline updated.")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()