# AI-Supported Maintenance Request Intake

Prototype for CEN 4010 (Case and Workflow Intelligence pattern).

**Status: AI suggestions and Policy check.** (Implementation Guidelines steps 1–4)

* **Case + state store** and **Case intake service** (from the previous stage)
* **AI model API adapter** (`app/ai_client.py`): Claude through the Anthropic API, plus an offline rule-based
  stand-in (`mock-rules-v1.0`) so everything runs without an API key
* **Workflow orchestrator** (`app/orchestrator.py`): sends redacted text to the AI, checks every response
  (category and urgency come from the fixed lists, supporting excerpts must appear in the message, the work order is
  120 words or fewer), retries once, and falls back to *Unclassified – manual triage required*
* **Policy check** (`app/policy.py`): the rule-based emergency keywords run alongside the AI, including disguised
  cases like water near the breaker box, plus the cost threshold and after-hours rules
* **Release gate** (`scripts/run_eval.py`): runs the 40-request test set against NFR-08

```bash
pip install -r requirements.txt
pytest -q
python -m scripts.run_eval                      # offline model
python -m scripts.run_eval --provider claude    # needs ANTHROPIC_API_KEY
```

Next: the human workbench, the approval gate, notifications, the SLA monitor, and the web UI.
