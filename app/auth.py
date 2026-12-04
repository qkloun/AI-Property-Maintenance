"""Authentication and roles (NFR-02). Prototype-grade: PBKDF2 hashes + bearer session tokens."""
import hashlib
import secrets

from . import clock, config, db


def _hash(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 200_000).hex()


def seed_users() -> None:
    conn = db.get()
    for username, pw, role, name in config.DEMO_USERS:
        if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone() is None:
            salt = secrets.token_hex(16)
            conn.execute("INSERT INTO users VALUES (?,?,?,?,?)", (username, _hash(pw, salt), salt, role, name))


def login(username: str, password: str) -> str | None:
    row = db.get().execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if row is None or not secrets.compare_digest(row["password_hash"], _hash(password, row["salt"])):
        return None
    token = secrets.token_urlsafe(32)
    db.get().execute("INSERT INTO sessions VALUES (?,?,?)", (token, username, clock.iso()))
    return token


def logout(token: str) -> None:
    db.get().execute("DELETE FROM sessions WHERE token=?", (token,))


def user_for_token(token: str | None) -> dict | None:
    if not token:
        return None
    row = db.get().execute(
        "SELECT u.username, u.role, u.display_name FROM sessions s JOIN users u ON u.username=s.username WHERE s.token=?",
        (token,),
    ).fetchone()
    return dict(row) if row else None
