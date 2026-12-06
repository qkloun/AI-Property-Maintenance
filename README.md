# AI-Supported Maintenance Request Intake — Working Prototype

CEN 4010 Final Project by Yunus Karatas. A prototype that helps small property management firms triage tenant maintenance requests: AI suggests, staff decide. Tenants submit requests, the AI proposes a category, urgency, missing info, clarifying questions and a draft work order, and **a human approves every outbound action**.

## Running the prototype

The prototype runs locally. These steps are the demonstration path, in place of a hosted deployment.
Allow about 5 minutes from cloning to a working demo.

### Prerequisites
- Python 3.10 or newer (`python3 --version`)
- Git
- Optional: an Anthropic API key, to use the real AI model. Without one, the app uses a built-in offline stand-in.

### 1. Set up
```bash
git clone https://github.com/qkloun/AI-Property-Maintenance.git
cd AI-Property-Maintenance
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```
On Windows, activate the environment with `.venv\Scripts\activate` instead.

### 2. Check that it works
```bash
python3 -m pytest -q
```
Expected result: **61 passed**.

### 3. Start the app
```bash
uvicorn app.main:app
```
To use the real model, set the key first (it is never stored in the repo).
On macOS or Linux, run the first line, paste the key and press Enter (nothing shows while you paste):

```bash
read -s ANTHROPIC_API_KEY && export ANTHROPIC_API_KEY
uvicorn app.main:app
```
On Windows PowerShell:
```powershell
$env:ANTHROPIC_API_KEY = "<your key>"
uvicorn app.main:app
```
The header of the staff page shows which model is active (`mock-rules-v1.0` or `claude-haiku-5-5`).

| Page | URL | Login |
|---|---|---|
| Tenant request form | http://localhost:8000/ | none |
| Staff workbench | http://localhost:8000/staff | `coordinator` / `coord123` or `manager` / `manager123` |

### 4. Demo walkthrough
 
#### Normal path
 
1. On the tenant form, submit: *"No heat in the apartment since last night."* Optionally attach a photo
   (a preview appears before sending). Note the request number.
2. Sign in to `/staff` as coordinator. Open the request: the tenant message comes first, then a box marked
   **"AI suggestion – not reviewed."** Click **Show details** to see its category, urgency, reason and the quotes
   it relied on. An attached photo shows as a thumbnail; click it to view full size.
3. Enter an estimated cost under $500, then click **Approve & dispatch**. The **Outbox** tab shows the work order and
   who approved it. Back on the tenant form, **Check status** shows *Dispatched*.
 
#### Emergency and control paths
 
4. Submit: *"There's a slight drip near the breaker box in the hallway closet."* It goes straight to the top of
   the queue as **Escalated**, a red **"emergencies need attention"** line appears above the queue, and the
   notification bell's count goes up for both coordinator and manager.
5. Approve any request with a cost of **$750**. The coordinator sees *"Waiting for the property manager to
   approve."* Sign out, sign in as manager, and approve it with **Approve as manager & dispatch**.
 
#### Failure paths
 
6. Tick **AI outage** (demo controls), then submit a request. It still enters the queue, labeled
   **"Unclassified – manual triage required."**
7. Tick **Notification failure**, then approve a request. It stays **Approved**, a notification appears in the
   bell, and the case shows a **Retry** button.
8. Click **Clock +16 min**. Unreviewed emergencies show **OVERDUE** in the queue, and the bell shows one merged
   "overdue" line linking to each case.
 
#### Privacy check
 
9. Open the **Prompt log** tab. The text sent to the AI contains no tenant names, phone numbers or emails.

### 5. Evaluate
Run the 40-request synthetic test set with the offline stand-in:
```bash
python3 -m scripts.run_eval
```
Or with the real model (needs the API key):
```bash
python3 -m scripts.run_eval --provider claude
```
`run_eval` prints category match, emergencies caught (and how many the AI caught **alone** vs. with the
keyword rule), false escalations, the prompt-privacy check, and every mismatch. It exits non-zero
("release blocked") if any emergency is missed, category match is below 85%, contact info appears in a prompt,
or results fall below the saved baseline for that provider (NFR-07).

Saved results from the real model are in `docs/eval/`. After a passing run, `--update-baseline` saves it as the
new baseline that future runs must match.

### Troubleshooting
| Problem | Fix |
|---|---|
| `command not found: uvicorn` | Activate the virtual environment: `source .venv/bin/activate` |
| `Address already in use` | Another copy is running. Stop it with Ctrl+C, or use `uvicorn app.main:app --port 8001` |
| Model-not-found error | `export MI_CLAUDE_MODEL=claude-sonnet-5-5`, then restart |
| To start over with an empty database | Stop the app and delete `maintenance.db` |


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
| Staff alerts (bell, emergency line) | `app/alerts.py`, `static/staff.html` | FR-04, FR-11, NFR-06 |

The approval gate is enforced **inside** `notifications.send()`: it refuses any message without an audit entry
that is an approval, for the same case, by a real coordinator/manager account.

## Interpretations made while implementing

The report left a few things open; these are the choices made (change them in `app/config.py` / `app/status.py`):

* **Status transitions.** Added `Received → Escalated/Approved`, `Awaiting Tenant Info → AI Suggested` and *open status → Closed* for rejections. Manager approval is a flag/queue, not a separate status. 
* **Estimated cost** is entered by the coordinator when approving (the AI never estimates or approves costs).
* **Unclassified** cases get the 4-hour (urgent) review deadline. The SLA clock restarts when a tenant answers questions.
* **"Unsure" (FR-04)** = confidence < 0.6, AI unavailable, or AI and keyword rule disagree → *priority review* flag.
* **After hours** = before 08:00, after 18:00, or weekends.
* **Prompt v1.1** uses flat work-order fields, because the real model sometimes returned the nested version as broken text.
* **Alerts** appear in a notification bell with an unread count. Overdue alerts are merged into one line, and
  emergencies also show as a red line above the queue (FR-04: alert immediately). An alert stops showing once its
  case is Approved, Dispatched or Closed; it stays in the database for the record.
* Work orders over 120 words or with an excerpt not found in the message are treated as invalid AI output
  (retry once, then Unclassified), per the Error Handling table.

## Prototype limits

- The prompt was tuned on the same 40 messages it is scored on, so 97.5% is likely optimistic. 
- The test labels were written by AI, not by a property manager.
- Login and the tenant status lookup are demo-grade; notifications are simulated.
- Duplicate or repeated reports of the same issue (e.g., a tenant submitting several times) are not merged.
  Each submission becomes a separate case; a coordinator would merge them by hand.