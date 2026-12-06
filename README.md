# AI-Supported Maintenance Request Intake — Working Prototype

Implements the design in *CEN 4010 Assignment 3* (Case and Workflow Intelligence pattern).
Tenants submit requests, the AI proposes a category, urgency, missing info, clarifying questions and a
draft work order, and **a human approves every outbound action**.

## Running the prototype

The prototype runs locally. These steps are the demonstration path, in place of a hosted deployment.
Allow about 5 minutes from cloning to a working demo.

### Prerequisites
- Python 3.10 or newer (`python3 --version`)
- Git
- Optional: an Anthropic API key, to use the real AI model. Without one, the app uses a built-in offline stand-in.

### 1. Set up
```bash
git clone https://github.com/<your-username>/AI-Property-Maintenance.git
cd AI-Property-Maintenance
python3 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Check that it works
```bash
python3 -m pytest -q                 # expected: 58 passed
```

### 3. Start the app
```bash
uvicorn app.main:app
```
To use the real model, set the key first (it is never stored in the repo):
```bash
read -s ANTHROPIC_API_KEY && export ANTHROPIC_API_KEY     # paste the key, then Enter
uvicorn app.main:app
```
The header of the staff page shows which model is active (`mock-rules-v1.0` or `claude-haiku-5-5`).

| Page | URL | Login |
|---|---|---|
| Tenant request form | http://localhost:8000/ | none |
| Staff workbench | http://localhost:8000/staff | `coordinator` / `coord123` or `manager` / `manager123` |

### 4. Demo walkthrough

**Normal path**
1. On the tenant form, submit: *"No heat in the apartment since last night."* Note the request number.
2. Sign in to `/staff` as coordinator. The request is in the queue, marked **"AI suggestion – not reviewed,"**
   with its category, urgency, reason and highlighted quotes from the message.
3. Enter an estimated cost under $500, then click **Approve & dispatch**. The **Outbox** tab shows the work order and
   who approved it. Back on the tenant form, **Check status** shows *Dispatched*.

**Emergency and control paths**
4. Submit: *"There's a slight drip near the breaker box in the hallway closet."* It goes straight to the top of
   the queue as **Escalated**, and an alert appears for both coordinator and manager.
5. Approve any request with a cost of **$750**. It goes to the manager instead of being dispatched. Sign in as
   manager to approve it.

**Failure paths**
6. Tick **AI outage** (demo controls), then submit a request. It still enters the queue, labeled
   **"Unclassified – manual triage required."**
7. Tick **Notification failure**, then approve a request. It stays **Approved** with an alert and a **Retry** button.
8. Click **Clock +16 min**. Unreviewed emergencies show **OVERDUE** and trigger alerts.

**Privacy check**
9. Open the **Prompt log** tab. The text sent to the AI contains no tenant names, phone numbers or emails.

### 5. Evaluate
```bash
python3 -m scripts.run_eval                       # offline stand-in
python3 -m scripts.run_eval --provider claude     # real model (needs the API key)
```
Saved results from the real model are in `docs/eval/`.

### Troubleshooting
| Problem | Fix |
|---|---|
| `command not found: uvicorn` | Activate the virtual environment: `source .venv/bin/activate` |
| `Address already in use` | Another copy is running. Stop it with Ctrl+C, or use `uvicorn app.main:app --port 8001` |
| Model-not-found error | `export MI_CLAUDE_MODEL=claude-sonnet-5-5`, then restart |
| To start over with an empty database | Stop the app and delete `maintenance.db` |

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
