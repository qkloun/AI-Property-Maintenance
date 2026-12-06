# AI-Supported Maintenance Request Intake — Working Prototype

Implements the design in *CEN 4010 Assignment 3* (Case and Workflow Intelligence pattern).
Tenants submit requests, the AI proposes a category, urgency, missing info, clarifying questions and a
draft work order, and **a human approves every outbound action**.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

* Tenant form: http://localhost:8000/
* Staff workbench: http://localhost:8000/staff — `coordinator / coord123` or `manager / manager123`
* API docs (auto-generated): http://localhost:8000/docs

### Using Claude instead of the offline model

By default the app runs with **`mock-rules-v1.0`**, a deterministic rule-based stand-in, so everything works
with no API key. To use Claude:

```bash
export ANTHROPIC_API_KEY=sk-ant-...           # Windows PowerShell: $env:ANTHROPIC_API_KEY="..."
export MI_CLAUDE_MODEL=claude-haiku-5-5       # optional, this is the default
uvicorn app.main:app --reload
```

The header badge shows which model and prompt version are active.

## Run the tests and the release gate

```bash
pytest -q                                  # 55 tests, named by FR/NFR ID
python -m scripts.run_eval                 # 40-request synthetic test set (NFR-08 gate)
python -m scripts.run_eval --provider claude --update-baseline
```

`run_eval` prints category match, emergencies caught (and how many the AI caught **alone** vs. with the
keyword rule), false escalations, prompt-privacy check, and every mismatch. It exits non-zero
("release blocked") if any emergency is missed, category match < 85 %, contact info appears in a prompt,
or results fall below the saved baseline for that provider (NFR-07).

> **Important for your report:** the mock's 95 % category score is not meaningful evidence — the same
> person wrote the mock's rules and the test labels. Run the eval with `--provider claude` for real numbers.

## Demo script (≈5 minutes)

1. On `/staff`, sign in as coordinator. Click **+ 8 sample requests**.
2. Open an escalated case: note the orange **Policy check** box (e.g. "water near electrical — AI and keyword
   rule disagree"), the purple dashed **"AI suggestion – not reviewed"** box, and the highlighted excerpts.
3. Edit a field and enter a cost of 750 → **Approve** → it goes to the manager instead of dispatch.
4. Sign out, sign in as manager → **Manager** tab → approve → see the work order in **Outbox** with the approver.
5. Tick **AI outage**, submit a request from the tenant form → it appears as *Unclassified – manual triage required*.
6. Click **Clock +16 min** → overdue alerts fire for unreviewed emergencies.
7. **Prompt log** tab: show no names/phones/emails were sent to the model.

## Architecture → code map

| Component (report) | File | Requirements |
|---|---|---|
| Case + state store | `app/db.py`, `app/status.py` | FR-10 |
| Case intake service | `app/intake.py` | FR-01, NFR-01 |
| Workflow orchestrator + AI model API | `app/orchestrator.py`, `app/ai_client.py` | FR-02/03/05/06, NFR-03/05/06/07/10 |
| Policy check (control point) | `app/policy.py` | FR-04, FR-09 |
| Task + queue service | `app/main.py` (`/api/queue`) | FR-07 |
| Human workbench | `app/workbench.py`, `static/staff.html` | FR-07, FR-08, NFR-02, NFR-04 |
| Outcome + audit record | `app/audit.py` | FR-08, NFR-09 |
| Notification service (simulated) | `app/notifications.py` | FR-07, NFR-09 |
| Deadline + SLA monitor | `app/sla.py` | FR-11 |

The approval gate is enforced **inside** `notifications.send()`: it refuses any message without an audit entry
that is an approval, for the same case, by a real coordinator/manager account.

## Interpretations made while implementing

The report left a few things open; these are the choices made (change them in `app/config.py` / `app/status.py`):

* **Status transitions.** Added `Received → Escalated/Approved` (AI down: keyword emergencies still escalate,
  coordinator can triage by hand), `Awaiting Tenant Info → AI Suggested` (tenant answer is re-run through the AI),
  and *open status → Closed* for rejections. Manager approval is a flag/queue, not a separate status.
* **Estimated cost** is entered by the coordinator when approving (the AI never estimates or approves costs).
* **After hours** = before 08:00, after 18:00, or weekends.
* **Unclassified** cases get the 4-hour (urgent) review deadline. The SLA clock restarts when a tenant answers questions.
* **"Unsure" (FR-04)** = confidence < 0.6, AI unavailable, or AI and keyword rule disagree → *priority review* flag.
* Work orders over 120 words or with an excerpt not found in the message are treated as invalid AI output
  (retry once, then Unclassified), per the Error Handling table.

## Small fixes for the report itself

* Implementation Guidelines lists steps 1–7 twice (8–14 are duplicates).
* Duplicated text: FR-09 validation question, NFR-07 category name, the Deadline + SLA monitor row, and
  "Invalid AI response" in the Error Handling table.
* The diagram notes say "orange boxes" in one place and "coral" in another.

## Prototype limits

Synthetic data only. Notifications are simulated (the Outbox). Demo login and tenant status lookup
(request # + unit) are not production-grade security. SQLite single-file database.
