# AI-Supported Maintenance Request Intake

Prototype for CEN 4010 (Case and Workflow Intelligence pattern).

**Status: foundation.** This stage has the components every other part depends on
(Implementation Guidelines steps 1–2):

* **Case + state store** (`app/db.py`, `app/status.py`): SQLite schema, the status rules, and the audit log
* **Case intake service** (`app/intake.py`): field validation (FR-01) and keeping contact info separate and out of the message text (NFR-01)
* Staff accounts and roles (`app/auth.py`, NFR-02)
* A 40-request synthetic test set with hand labels (`data/synthetic_requests.json`)

```bash
pip install -r requirements.txt
pytest -q
```

Next: the AI model adapter, the workflow orchestrator, and the Policy check.
