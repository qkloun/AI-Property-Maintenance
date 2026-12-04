"""Case intake service: validates fields, assigns ID, separates contact info (FR-01, NFR-01)."""
import re
from datetime import datetime

from . import audit, clock, config, db, status


class IntakeError(ValueError):
    pass


EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE_RE = re.compile(r"(?:\+?1[\s.-]?)?\(?\b\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}\b")
UNIT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-_/ ]{0,19}$")


def redact(text: str, tenant_name: str | None = None) -> str:
    """Strip contact details that a tenant may have typed into the message body."""
    text = EMAIL_RE.sub("[email removed]", text)
    text = PHONE_RE.sub("[phone removed]", text)
    if tenant_name:
        for part in {tenant_name.strip(), *tenant_name.split()}:
            if len(part) >= 3:
                text = re.sub(rf"\b{re.escape(part)}\b", "[name removed]", text, flags=re.IGNORECASE)
    return text


def validate(payload: dict) -> dict:
    errors = []
    unit_id = (payload.get("unit_id") or "").strip()
    message = (payload.get("message") or "").strip()
    channel = (payload.get("channel") or "").strip().lower()
    ts = (payload.get("submitted_at") or "").strip()

    if not unit_id:
        errors.append("unit_id is required")
    elif not UNIT_RE.match(unit_id):
        errors.append("unit_id has an invalid format")
    if not message:
        errors.append("message is required")
    elif len(message) < 5:
        errors.append("message is too short to describe a problem")
    elif len(message) > 4000:
        errors.append("message is too long (max 4000 characters)")
    if not channel:
        errors.append("channel is required")
    elif channel not in config.CHANNELS:
        errors.append(f"channel must be one of {', '.join(config.CHANNELS)}")
    submitted_at = None
    if not ts:
        errors.append("submitted_at timestamp is required")
    else:
        try:
            submitted_at = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            if submitted_at.tzinfo is not None:
                submitted_at = submitted_at.astimezone().replace(tzinfo=None)
        except ValueError:
            errors.append("submitted_at must be an ISO-8601 timestamp")
    if errors:
        raise IntakeError("; ".join(errors))
    return {"unit_id": unit_id, "message": message, "channel": channel,
            "submitted_at": submitted_at.replace(microsecond=0).isoformat()}


def create_case(payload: dict, photo: tuple[str, str, bytes] | None = None) -> int:
    clean = validate(payload)
    contact = {k: (payload.get(k) or "").strip() or None for k in ("tenant_name", "tenant_phone", "tenant_email")}
    redacted = redact(clean["message"], contact["tenant_name"])
    conn = db.get()
    with db.lock():
        cur = conn.execute(
            "INSERT INTO cases(unit_id, channel, submitted_at, message, has_photo, status, review_label, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (clean["unit_id"], clean["channel"], clean["submitted_at"], redacted, 1 if photo else 0,
             status.RECEIVED, config.LABEL_UNCLASSIFIED, clock.iso()),
        )
        case_id = cur.lastrowid
        conn.execute("INSERT INTO tenant_contacts(case_id, name, phone, email) VALUES (?,?,?,?)",
                     (case_id, contact["tenant_name"], contact["tenant_phone"], contact["tenant_email"]))
        if photo:
            conn.execute("INSERT INTO attachments(case_id, filename, content_type, data) VALUES (?,?,?,?)",
                         (case_id, photo[0], photo[1], photo[2]))
    audit.record(case_id, "system", "case_received", None, {**clean, "message": redacted})
    return case_id
