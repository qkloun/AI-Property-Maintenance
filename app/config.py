"""Central configuration. Rules and thresholds come from the Assignment 3 report,
not from the AI (see "AI-Assisted Development Boundaries")."""
import os

DB_PATH = os.environ.get("MI_DB_PATH", "maintenance.db")

# --- AI model (NFR-07: model + prompt version are recorded on every suggestion) ---
# "mock" runs fully offline with a deterministic rule-based stand-in.
# "claude" calls the Anthropic API (needs ANTHROPIC_API_KEY).
AI_PROVIDER = os.environ.get("MI_AI_PROVIDER", "claude" if os.environ.get("ANTHROPIC_API_KEY") else "mock")
CLAUDE_MODEL = os.environ.get("MI_CLAUDE_MODEL", "claude-haiku-5-5")
AI_TIMEOUT_SECONDS = float(os.environ.get("MI_AI_TIMEOUT", "8"))  # NFR-06: suggestions within 10 s

# --- Fixed lists (FR-02, FR-03, FR-10) ---
CATEGORIES = ["plumbing", "electrical", "HVAC", "appliance", "pest", "structural", "other"]
URGENCIES = ["emergency", "urgent", "routine"]
URGENCY_RANK = {"emergency": 0, "urgent": 1, "routine": 2, None: 1}  # unclassified sorts with urgent
VENDOR_TYPES = {
    "plumbing": "Plumber", "electrical": "Electrician", "HVAC": "HVAC technician",
    "appliance": "Appliance repair", "pest": "Pest control", "structural": "General contractor",
    "other": "General maintenance",
}
CHANNELS = ["web", "sms", "email", "phone"]

# --- Policy check (FR-09, Processing rule 2) ---
COST_THRESHOLD = float(os.environ.get("MI_COST_THRESHOLD", "500"))
BUSINESS_HOURS = (8, 18)        # 08:00-18:00 local, Mon-Fri; anything else is after-hours

# --- Review deadlines (FR-11, Processing rule 6), in seconds ---
REVIEW_DEADLINES = {"emergency": 15 * 60, "urgent": 4 * 3600, "routine": 24 * 3600}
UNCLASSIFIED_DEADLINE = REVIEW_DEADLINES["urgent"]  # design choice: unclassified treated as urgent
SLA_CHECK_INTERVAL = int(os.environ.get("MI_SLA_INTERVAL", "30"))

# --- Readability (NFR-05) ---
MAX_WORK_ORDER_WORDS = 120
MAX_CLARIFYING_QUESTIONS = 2

# --- Labels (NFR-04, NFR-10) ---
LABEL_UNREVIEWED = "AI suggestion – not reviewed"
LABEL_REVIEWED = "Reviewed by human"
LABEL_UNCLASSIFIED = "Unclassified – manual triage required"

# --- Demo users (NFR-02). Synthetic prototype only. ---
DEMO_USERS = [
    ("coordinator", "coord123", "coordinator", "Casey Coordinator"),
    ("manager", "manager123", "manager", "Morgan Manager"),
]
