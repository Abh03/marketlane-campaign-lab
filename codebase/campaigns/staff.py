"""Local staff accounts, server-side sessions, and role checks for Campaign Studio."""

import argparse
import hashlib
import re
import secrets
from getpass import getpass
from pathlib import Path

from fastapi import HTTPException

from draft_store import connect, database_url


ROLES = ("VIEWER", "ANALYST", "MANAGER", "APPROVER")
WRITERS = {"ANALYST", "MANAGER"}
COOKIE = "marketlane_staff"
SESSION_SECONDS = 8 * 60 * 60
ITERATIONS = 600_000
USERNAME = re.compile(r"[a-z0-9][a-z0-9_.-]{2,39}")
SESSION_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
LOGIN_LOCK = 81402651
FAKE_HASH = "0" * 32 + ":" + "0" * 64


def initialize_staff(db):
    db.execute("SELECT pg_advisory_xact_lock(%s)", (LOGIN_LOCK,))
    db.execute(Path(__file__).with_name("staff_schema.sql").read_text(encoding="utf-8"))


def password_digest(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), ITERATIONS).hex()


def create_account(db, username, role, password):
    username = username.strip().lower()
    if not USERNAME.fullmatch(username):
        raise ValueError("Use 3–40 letters, digits, dots, hyphens or underscores for the username.")
    if role not in ROLES or not 12 <= len(password) <= 128:
        raise ValueError("Choose a valid role and a password of 12–128 characters.")
    salt = secrets.token_hex(16)
    row = db.execute("""
        INSERT INTO ml_staff (username, role, password_hash) VALUES (%s, %s, %s)
        ON CONFLICT (username) DO NOTHING RETURNING username
    """, (username, role, f"{salt}:{password_digest(password, salt)}")).fetchone()
    if not row:
        raise ValueError("This staff username already exists.")
    return username


def audit(db, actor, action, outcome, *, campaign_id=None, revision=None):
    db.execute("""
        INSERT INTO ml_staff_audit (username, role, action, outcome, campaign_id, revision)
        VALUES (%s, %s, %s, %s, %s, %s)
    """, (actor["username"] if actor else None, actor["role"] if actor else "GUEST",
          action, outcome, campaign_id, revision))


def session_hash(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def sign_in(url, username, password, previous_token=None):
    with connect(url) as db:
        db.execute("SELECT pg_advisory_xact_lock(%s)", (LOGIN_LOCK,))
        recent = db.execute("""
            SELECT count(*) AS failures FROM ml_staff_audit
            WHERE action = 'SIGN_IN' AND outcome = 'DENIED'
            AND recorded_at >= clock_timestamp() - interval '5 minutes'
        """).fetchone()
        if recent["failures"] >= 20:
            raise HTTPException(429, "Too many failed sign-ins. Try again in five minutes.")
        account = db.execute("SELECT * FROM ml_staff WHERE username = %s", (username.strip().lower(),)).fetchone()
        salt, expected = (account["password_hash"] if account else FAKE_HASH).split(":")
        valid = secrets.compare_digest(password_digest(password[:128], salt), expected)
        if not valid or not account or not 12 <= len(password) <= 128:
            audit(db, None, "SIGN_IN", "DENIED")
            return None
        delete_session(db, previous_token)
        db.execute("DELETE FROM ml_staff_sessions WHERE expires_at <= clock_timestamp()")
        token = secrets.token_urlsafe(32)
        db.execute("""
            INSERT INTO ml_staff_sessions (token_hash, username, expires_at)
            VALUES (%s, %s, clock_timestamp() + make_interval(secs => %s))
        """, (session_hash(token), account["username"], SESSION_SECONDS))
        audit(db, account, "SIGN_IN", "ALLOWED")
        return token


def delete_session(db, token):
    if token and SESSION_TOKEN.fullmatch(token):
        db.execute("DELETE FROM ml_staff_sessions WHERE token_hash = %s", (session_hash(token),))


def current_staff(db, token):
    if not token or not SESSION_TOKEN.fullmatch(token):
        return None
    return db.execute("""
        SELECT s.username, s.role FROM ml_staff s JOIN ml_staff_sessions t USING (username)
        WHERE t.token_hash = %s AND t.expires_at > clock_timestamp()
    """, (session_hash(token),)).fetchone()


def actor_for(request, action=None, *, roles=ROLES, campaign_id=None):
    with connect(request.app.state.database_url) as db:
        actor = current_staff(db, request.cookies.get(COOKIE))
        if action and (not actor or actor["role"] not in roles):
            audit(db, actor, action, "DENIED", campaign_id=campaign_id)
    if action and (not actor or actor["role"] not in roles):
        raise HTTPException(403, "Your staff role cannot do that." if actor else "Sign in as staff to do that.")
    return actor


def require_same_origin(request):
    origin = f"{request.url.scheme}://{request.headers['host']}"
    if request.headers.get("origin") != origin:
        raise HTTPException(403, "Submit this action from Campaign Studio.")


def main():
    parser = argparse.ArgumentParser(description="Create a local MarketLane staff account.")
    parser.add_argument("username")
    parser.add_argument("role", choices=ROLES)
    args = parser.parse_args()
    password = getpass("Staff password: ")
    if password != getpass("Repeat password: "):
        parser.exit(1, "Passwords did not match.\n")
    try:
        with connect(database_url()) as db:
            initialize_staff(db)
            username = create_account(db, args.username, args.role, password)
    except ValueError as error:
        parser.exit(1, f"{error}\n")
    print(f"Created {args.role.lower()} account {username}.")


if __name__ == "__main__":
    main()
