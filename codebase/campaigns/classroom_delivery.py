"""Operator commands for the separate MarketLane classroom email test."""

import argparse
import hashlib
import json
import math
import os
import re
import secrets
from datetime import datetime, time, timedelta, timezone
from getpass import getpass
from html import escape
from pathlib import Path
from time import sleep
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

from classroom_email import EmailRejected, EmailUncertain, Resend
from draft_store import connect, database_url, lock_writes
from inspect_beauty_audience import SEGMENT_OUTPUT


FIXTURE_ID = "classroom-repeat-buyers-v1"
LINK_FIXTURE_ID = "classroom-repeat-buyers-links-v1"
LESS_RECENT_LINK_FIXTURE_ID = "classroom-less-recent-buyers-links-v1"
LINK_FIXTURE = {
    "segment_id": "group_2",
    "subject": "[Classroom test] Explore the MarketLane demo catalog",
    "body": "This is an IIT Madras classroom demonstration. Explore a sample catalog of everyday favorites. "
            "The catalog is fictional and there is nothing to buy.",
}
LINK_FIXTURES = {
    LINK_FIXTURE_ID: LINK_FIXTURE,
    LESS_RECENT_LINK_FIXTURE_ID: {
        "segment_id": "group_3",
        "subject": "[Classroom test] Find ideas for your next shop",
        "body": "This is an IIT Madras classroom demonstration. Browse a fictional catalog for ideas for a future shop. "
                "There is nothing to buy.",
    },
}
LINK_ROUTES = {copy["segment_id"]: fixture_id for fixture_id, copy in LINK_FIXTURES.items()}
DEMO_PERSONAS = {"group_2": (53, 8, 2), "group_3": (93, 4, 4)}
REHEARSAL_SCHEMA = "marketlane_classroom_rehearsal"
CLASSROOM_ZONE = ZoneInfo("Asia/Kolkata")
FIXTURE = {
    "segment_id": "group_2",
    "subject": "[Classroom test] Refresh your favorites",
    "body": (
        "This is a MarketLane classroom demonstration. Take a moment to revisit your go-to items. "
        "There is no real offer or purchase.\n\n"
        "Reply RECEIVED {code} to confirm you saw this email, or reply STOP to opt out."
    ),
}


def now_utc():
    return datetime.now(timezone.utc)


def public_origin():
    value = os.getenv("MARKETLANE_RECIPIENT_URL", "").strip().rstrip("/")
    parts = urlsplit(value)
    if (parts.scheme != "https" or not parts.hostname or parts.username or parts.password
            or parts.path or "?" in value or "#" in value
            or not re.fullmatch(r"[A-Za-z0-9.-]+(?::[0-9]{1,5})?", parts.netloc)):
        return None
    return value


def token_digest(token):
    return hashlib.sha256(token.strip().encode("utf-8")).hexdigest()


def mailbox(destination):
    address = destination.strip().lower()
    if not re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[a-z0-9-]+(?:\.[a-z0-9-]+)+", address):
        raise ValueError("Enter one valid classroom email address.")
    local, domain = address.rsplit("@", 1)
    if domain.split(".")[-1] in {"test", "invalid", "localhost", "example"} or domain in {
        "example.com", "example.org", "example.net",
    }:
        raise ValueError("Synthetic and reserved addresses are blocked.")
    if domain in {"gmail.com", "googlemail.com"}:
        local, domain = local.split("+")[0].replace(".", ""), "gmail.com"
    return address, f"{local}@{domain}"


def persona_for(days, orders, visits):
    if not math.isfinite(days) or days < 0 or orders < 1 or visits < 0:
        raise ValueError("Use a persona with at least one delivered order and nonnegative recency and visits.")
    run = json.loads((SEGMENT_OUTPUT / "segment_run.json").read_text(encoding="utf-8"))
    values = [days, orders, visits]
    point = [(math.log1p(value) - mean) / scale for value, mean, scale in zip(
        values, run["scaler_means"], run["scaler_scales"], strict=True
    )]
    segment = min(sorted(run["centers"]), key=lambda label: math.dist(point, run["centers"][label]))
    return {"days_since_order": days, "delivered_orders": orders, "recent_app_visits": visits,
            "segment_id": segment, "segment_run_id": run["run_id"]}


def link_routes(scope):
    return LINK_ROUTES if scope == "classmates" else {"group_2": LINK_FIXTURE_ID}


def demo_persona(scope, group):
    if not isinstance(group, str) or group not in link_routes(scope):
        raise ValueError("Choose a supported classroom test persona.")
    persona = persona_for(*DEMO_PERSONAS[group])
    if persona["segment_id"] != group:
        raise ValueError("The test persona no longer matches the saved clustering run.")
    return persona


def recipient_link_fixture(url, scope, alias):
    with connect(url) as db:
        row = db.execute("SELECT persona->>'segment_id' AS segment FROM ml_classroom_recipients WHERE alias = %s",
                         (alias,)).fetchone()
    fixture_id = link_routes(scope).get(row["segment"]) if row else None
    if fixture_id is None:
        raise ValueError("The recipient has no matching classroom test fixture.")
    return fixture_id


def fixture_copy(fixture_id):
    if fixture_id == FIXTURE_ID:
        return FIXTURE
    if fixture_id not in LINK_FIXTURES:
        raise ValueError("Unknown classroom fixture.")
    return LINK_FIXTURES[fixture_id]


def initialize_classroom(url):
    with connect(url) as db:
        lock_writes(db)
        db.execute(Path(__file__).with_name("classroom_schema.sql").read_text(encoding="utf-8"))


def rehearsal_url(url, *, link_rehearsal=False):
    schema = "marketlane_classroom_link_rehearsal" if link_rehearsal else REHEARSAL_SCHEMA
    with connect(url) as db:
        lock_writes(db)
        db.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema)))
    options = conninfo_to_dict(url).get("options", "")
    return make_conninfo(url, options=f"{options} -csearch_path={schema}".strip())


def configured_mailer():
    provider = os.getenv("MARKETLANE_CLASSROOM_PROVIDER", "resend").strip().lower()
    if provider == "resend":
        return Resend()
    if provider == "gmail":
        from gmail_classroom import Gmail

        return Gmail()
    raise ValueError("MARKETLANE_CLASSROOM_PROVIDER must be gmail or resend.")


def audit(db, alias, action, detail=None):
    db.execute("INSERT INTO ml_classroom_audit (alias, action, detail) VALUES (%s, %s, %s)",
               (alias, action, detail))


def make_link(db, root, action, alias, *, fixture_id=None, days=7):
    token = secrets.token_urlsafe(24)
    db.execute("""
        INSERT INTO ml_classroom_links (token_digest, action, alias, fixture_id, expires_at)
        VALUES (%s, %s, %s, %s, %s)
    """, (token_digest(token), action, alias, fixture_id, now_utc() + timedelta(days=days)))
    return f"{root}/{action}/{token}"


def send_link_email(mailer, destination, subject, body, request_key, buttons):
    text = body + "\n\n" + "\n".join(f"{label}: {url}" for label, url in buttons)
    links = "".join(
        f'<p><a style="display:inline-block;padding:10px 16px;background:#23664e;color:white;'
        f'border-radius:6px;text-decoration:none" href="{escape(url, quote=True)}">{escape(label)}</a></p>'
        for label, url in buttons
    )
    return mailer.send(destination, subject, text, request_key,
                       html=f"<p>{escape(body)}</p>{links}")


def invite(url, mailer, alias, destination, persona, *, link_root=None):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", alias):
        raise ValueError("Use a short, nonidentifying alias with letters, digits, dashes or underscores.")
    try:
        destination, inbox_key = mailbox(destination)
    except ValueError:
        with connect(url) as db:
            audit(db, alias, "INVITE_BLOCKED", "invalid or synthetic mailbox")
        raise
    supported = LINK_ROUTES if link_root else {FIXTURE["segment_id"]}
    if persona["segment_id"] not in supported:
        raise ValueError("The practice persona must map to a supported classroom fixture.")
    code, key, now = secrets.token_urlsafe(18), f"classroom-verify/{secrets.token_hex(16)}", now_utc()
    with connect(url) as db:
        lock_writes(db)
        existing = db.execute("""
            SELECT * FROM ml_classroom_recipients WHERE alias = %s OR inbox_key = %s
        """, (alias, inbox_key)).fetchall()
        if existing:
            if len(existing) != 1 or existing[0]["alias"] != alias or existing[0]["destination"] != destination:
                raise ValueError("That alias or physical inbox already belongs to another classroom recipient.")
            recipient = existing[0]
            if recipient["opted_out_at"]:
                raise ValueError("That inbox has opted out of the classroom test.")
            if recipient["verified_at"] or (recipient["verification_expires_at"]
                                            and recipient["verification_expires_at"] > now):
                raise ValueError("Recipient already verified or has an invitation that is still valid.")
            db.execute("""
                UPDATE ml_classroom_recipients SET persona = %s, verification_digest = %s,
                verification_expires_at = %s WHERE alias = %s
            """, (Jsonb(persona), token_digest(code), now + timedelta(minutes=30), alias))
        else:
            db.execute("""
                INSERT INTO ml_classroom_recipients
                    (alias, destination, inbox_key, persona, verification_digest, verification_expires_at)
                VALUES (%s, %s, %s, %s, %s, %s)
            """, (alias, destination, inbox_key, Jsonb(persona), token_digest(code), now + timedelta(minutes=30)))
        if link_root:
            buttons = [("Review and opt in", f"{link_root}/opt-in/{code}"),
                       ("Opt out", make_link(db, link_root, "unsubscribe", alias, days=365))]
        audit(db, alias, "VERIFICATION_REQUESTED")
    try:
        if link_root:
            send_link_email(mailer, destination, "[Classroom test] Invitation to MarketLane",
                            "You asked to join the IIT Madras classroom demonstration. "
                            "Review the invitation and confirm if you would like one demo email. "
                            "The invitation expires in 30 minutes.", key, buttons)
        else:
            mailer.send(destination, "[Classroom test] Verify your MarketLane inbox",
                    "You asked to verify this inbox for an IIT Madras classroom demonstration. "
                    f"Your code is {code}. It expires in 30 minutes. "
                    "Give it to the operator only if you want to opt in to this test email.", key)
        result = "VERIFICATION_PROVIDER_ACCEPTED"
    except EmailRejected:
        result = "VERIFICATION_REJECTED"
    except EmailUncertain:
        result = "VERIFICATION_UNCERTAIN"
    with connect(url) as db:
        if result == "VERIFICATION_REJECTED":
            db.execute("""
                UPDATE ml_classroom_recipients SET verification_expires_at = CURRENT_TIMESTAMP
                WHERE alias = %s AND verification_digest = %s
            """, (alias, token_digest(code)))
        audit(db, alias, result)
    return result


def confirm(url, alias, code):
    with connect(url) as db:
        lock_writes(db)
        row = db.execute("SELECT * FROM ml_classroom_recipients WHERE alias = %s", (alias,)).fetchone()
        now = now_utc()
        if (not row or row["opted_out_at"] or not row["verification_digest"]
                or now >= row["verification_expires_at"]
                or not secrets.compare_digest(row["verification_digest"], token_digest(code))):
            raise ValueError("The confirmation code is invalid, expired or already used.")
        db.execute("""
            UPDATE ml_classroom_recipients SET verified_at = %s, consented_at = %s,
            verification_digest = NULL, verification_expires_at = NULL WHERE alias = %s
        """, (now, now, alias))
        audit(db, alias, "VERIFIED_AND_OPTED_IN", "email")


def qualified(recipient, group):
    return (recipient and recipient["verified_at"] and recipient["consented_at"] and not recipient["opted_out_at"]
            and recipient["persona"].get("segment_id") == group)


def approve(url, aliases, *, fixture_id=FIXTURE_ID):
    linked = fixture_id in LINK_FIXTURES
    copy = fixture_copy(fixture_id)
    if linked and len(aliases) != 1:
        raise ValueError("Approve one recipient at a time.")
    if not linked and (len(aliases) != 2 or len(set(aliases)) != 2):
        raise ValueError("Approve two distinct, opted-in classmates for this fixture.")
    with connect(url) as db:
        lock_writes(db)
        existing = db.execute("SELECT copy FROM ml_classroom_approvals WHERE fixture_id = %s",
                              (fixture_id,)).fetchone()
        if existing and not linked:
            raise ValueError("This fixture already has a frozen approval.")
        for alias in aliases:
            recipient = db.execute("SELECT * FROM ml_classroom_recipients WHERE alias = %s", (alias,)).fetchone()
            if not qualified(recipient, copy["segment_id"]):
                raise ValueError("Approve only verified, opted-in recipients with a matching persona.")
            mailbox(recipient["destination"])
        if not existing:
            db.execute("INSERT INTO ml_classroom_approvals (fixture_id, mode, copy) VALUES (%s, 'LIVE_TEST', %s)",
                       (fixture_id, Jsonb(copy)))
        elif existing["copy"].get("segment_id") != copy["segment_id"]:
            raise ValueError("Saved classroom copy does not match this fixture's group.")
        for alias in aliases:
            inserted = db.execute("""
                INSERT INTO ml_classroom_deliveries (fixture_id, alias, status, request_key)
                VALUES (%s, %s, 'APPROVED', %s)
                ON CONFLICT (fixture_id, alias) DO NOTHING
            """, (fixture_id, alias, f"classroom-delivery/{secrets.token_hex(16)}"))
            if inserted.rowcount:
                audit(db, alias, "APPROVED", fixture_id)


def next_allowed_send(now):
    local = now.astimezone(CLASSROOM_ZONE)
    if 8 <= local.hour < 21:
        return None
    day = local.date() + timedelta(days=local.hour >= 21)
    return datetime.combine(day, time(8), CLASSROOM_ZONE)


def schedule_send(db, alias, fixture_id, scheduled):
    changed = db.execute("""
        UPDATE ml_classroom_deliveries SET scheduled_for = %s
        WHERE fixture_id = %s AND alias = %s AND scheduled_for IS DISTINCT FROM %s
    """, (scheduled, fixture_id, alias, scheduled)).rowcount
    if changed:
        audit(db, alias, "SEND_QUEUED", f"Quiet hours until {scheduled.isoformat()}")


def send(url, mailer, alias, *, fixture_id=FIXTURE_ID, link_root=None):
    target_group = fixture_copy(fixture_id)["segment_id"]
    if (fixture_id in LINK_FIXTURES) != bool(link_root):
        raise ValueError("The classroom link fixture requires a recipient link base.")
    code = secrets.token_urlsafe(18)
    with connect(url) as db:
        lock_writes(db)
        row = db.execute("""
            SELECT d.status, d.request_key, d.scheduled_for, r.*, a.copy
            FROM ml_classroom_deliveries d JOIN ml_classroom_approvals a USING (fixture_id)
            JOIN ml_classroom_recipients r USING (alias)
            WHERE d.fixture_id = %s AND d.alias = %s AND a.mode = 'LIVE_TEST'
        """, (fixture_id, alias)).fetchone()
        now = now_utc()
        return_status = send_block(row, db, now, target_group)
        if return_status:
            if (row and row["status"] == "APPROVED" and row["scheduled_for"]
                    and return_status != "QUEUED"):
                db.execute("UPDATE ml_classroom_deliveries SET scheduled_for = NULL WHERE request_key = %s",
                           (row["request_key"],))
            if return_status == "QUEUED":
                return return_status
            audit(db, alias, "SEND_BLOCKED", return_status)
            return return_status
        scheduled = next_allowed_send(now)
        if scheduled is not None:
            schedule_send(db, alias, fixture_id, scheduled)
            return "QUEUED"
        db.execute("""
            UPDATE ml_classroom_deliveries SET status = 'IN_FLIGHT', attempted_at = %s,
            receipt_digest = %s, provider_name = %s, scheduled_for = NULL
            WHERE fixture_id = %s AND alias = %s
        """, (now, None if link_root else token_digest(code), getattr(mailer, "provider_name", None), fixture_id, alias))
        if link_root:
            buttons = [("Explore the demo catalog", make_link(db, link_root, "catalog", alias, fixture_id=fixture_id)),
                       ("Unsubscribe", make_link(db, link_root, "unsubscribe", alias, days=365))]
        audit(db, alias, "SEND_ATTEMPT_RESERVED")

    with connect(url) as db:
        lock_writes(db)
        recipient = db.execute("SELECT * FROM ml_classroom_recipients WHERE alias = %s", (alias,)).fetchone()
        scheduled = next_allowed_send(now_utc())
        still_eligible = qualified(recipient, target_group)
        if still_eligible:
            try:
                still_eligible = mailbox(recipient["destination"])[1] == row["inbox_key"]
            except ValueError:
                still_eligible = False
        if not still_eligible or scheduled is not None:
            db.execute("""
                UPDATE ml_classroom_deliveries SET status = 'APPROVED', attempted_at = NULL, receipt_digest = NULL
                WHERE fixture_id = %s AND alias = %s
            """, (fixture_id, alias))
            if link_root:
                db.execute("DELETE FROM ml_classroom_links WHERE token_digest = %s", (
                    token_digest(buttons[0][1].rsplit("/", 1)[-1]),
                ))
            if still_eligible and scheduled is not None:
                schedule_send(db, alias, fixture_id, scheduled)
                return "QUEUED"
            audit(db, alias, "SEND_BLOCKED", "eligibility changed after reservation")
            return "BLOCKED: eligibility changed"
        provider_id = None
        try:
            copy = row["copy"]
            if link_root:
                provider_id = send_link_email(mailer, recipient["destination"], copy["subject"], copy["body"],
                                              row["request_key"], buttons)
            else:
                provider_id = mailer.send(recipient["destination"], copy["subject"], copy["body"].format(code=code),
                                          row["request_key"])
            status = "ACCEPTED"
        except EmailRejected:
            status = "REJECTED"
        except EmailUncertain:
            status = "UNCERTAIN"
        db.execute("""
            UPDATE ml_classroom_deliveries SET status = %s, provider_id = %s, accepted_at = %s
            WHERE fixture_id = %s AND alias = %s
        """, (status, provider_id, now_utc() if provider_id else None, fixture_id, alias))
        audit(db, alias, status, fixture_id)
        return status


def send_block(row, db, now, target_group=None):
    if not row:
        return "BLOCKED: no approved delivery"
    if row["status"] != "APPROVED":
        return f"BLOCKED: existing status {row['status']}"
    if target_group is None:
        target_group = row.get("copy", FIXTURE)["segment_id"]
    if row.get("copy", FIXTURE).get("segment_id") != target_group:
        return "BLOCKED: fixture group mismatch"
    if not qualified(row, target_group):
        return "BLOCKED: verification or consent"
    try:
        mailbox(row["destination"])
    except ValueError:
        return "BLOCKED: synthetic or invalid destination"
    if row.get("scheduled_for") and row["scheduled_for"] > now:
        return "QUEUED"
    count = db.execute("""
        SELECT COUNT(*) AS n FROM ml_classroom_deliveries d JOIN ml_classroom_recipients r USING (alias)
        WHERE r.inbox_key = %s AND d.attempted_at >= %s AND d.status <> 'REJECTED'
    """, (row["inbox_key"], now - timedelta(days=7))).fetchone()["n"]
    return "BLOCKED: inbox frequency cap" if count >= 2 else None


def dispatch_due(url, mailer, *, fixture_id=FIXTURE_ID, link_root=None):
    with connect(url) as db:
        due = db.execute("""
            SELECT alias FROM ml_classroom_deliveries
            WHERE fixture_id = %s AND status = 'APPROVED' AND scheduled_for <= %s
            ORDER BY scheduled_for, alias
        """, (fixture_id, now_utc())).fetchall()
    return {row["alias"]: send(url, mailer, row["alias"], fixture_id=fixture_id, link_root=link_root) for row in due}


def mark_opted_out(db, alias, detail):
    result = db.execute("""
        UPDATE ml_classroom_recipients SET opted_out_at = CURRENT_TIMESTAMP
        WHERE alias = %s AND opted_out_at IS NULL
    """, (alias,))
    db.execute("""
        UPDATE ml_classroom_deliveries SET scheduled_for = NULL WHERE alias = %s AND status = 'APPROVED'
          AND scheduled_for IS NOT NULL
    """, (alias,))
    if result.rowcount:
        audit(db, alias, "OPTED_OUT", detail)


def opt_out(url, alias):
    with connect(url) as db:
        lock_writes(db)
        mark_opted_out(db, alias, "email")


def record_reply(url, alias, code):
    with connect(url) as db:
        lock_writes(db)
        row = db.execute("""
            SELECT status, receipt_digest, attempted_at FROM ml_classroom_deliveries
            WHERE fixture_id = %s AND alias = %s
        """, (FIXTURE_ID, alias)).fetchone()
        if (not row or not row["receipt_digest"] or now_utc() >= row["attempted_at"] + timedelta(days=7)
                or not secrets.compare_digest(row["receipt_digest"], token_digest(code))):
            raise ValueError("The reply code is incorrect or expired.")
        if row["status"] == "REPLIED":
            return
        if row["status"] not in {"ACCEPTED", "IN_FLIGHT", "UNCERTAIN"}:
            raise ValueError("That delivery is not awaiting a reply.")
        db.execute("""
            UPDATE ml_classroom_deliveries SET status = 'REPLIED', replied_at = CURRENT_TIMESTAMP
            WHERE fixture_id = %s AND alias = %s
        """, (FIXTURE_ID, alias))
        audit(db, alias, "REPLY_CODE_CONFIRMED", FIXTURE_ID)


def status(db):
    if not db.execute("SELECT to_regclass('ml_classroom_approvals') IS NOT NULL AS ready").fetchone()["ready"]:
        return None, []
    approval = db.execute("SELECT mode, copy, approved_at FROM ml_classroom_approvals WHERE fixture_id = %s",
                          (FIXTURE_ID,)).fetchone()
    recipients = db.execute("""
            SELECT r.alias, r.verified_at, r.consented_at, r.opted_out_at, d.status, d.accepted_at, d.replied_at,
                   d.delivery_outcome, d.scheduled_for
        FROM ml_classroom_recipients r LEFT JOIN ml_classroom_deliveries d
          ON d.alias = r.alias AND d.fixture_id = %s ORDER BY r.alias
    """, (FIXTURE_ID,)).fetchall()
    return approval, recipients


def require_approver():
    token = os.getenv("MARKETLANE_CLASSROOM_APPROVER_TOKEN", "")
    if len(token) < 16 or not secrets.compare_digest(token.encode(), getpass("Classroom approver token: ").encode()):
        raise ValueError("Valid local approver credentials are required.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rehearsal", action="store_true",
                        help="Use the isolated rehearsal database schema.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("preview", "status"):
        commands.add_parser(name)
    invitation = commands.add_parser("invite")
    invitation.add_argument("alias")
    invitation.add_argument("--days", type=float, required=True)
    invitation.add_argument("--orders", type=int, required=True)
    invitation.add_argument("--visits", type=int, required=True)
    for name in ("confirm", "send", "opt-out", "record-reply"):
        commands.add_parser(name).add_argument("alias")
    commands.add_parser("approve").add_argument("aliases", nargs="+")
    due = commands.add_parser("run-due", help="Process approved quiet-hours jobs that are now due")
    due.add_argument("--linked", action="store_true", help="Process the catalog-link fixture")
    due.add_argument("--watch", action="store_true", help="Check every 30 seconds until stopped")
    receipt = commands.add_parser("record-event", help="Record a delivery update verified in the provider console")
    receipt.add_argument("alias")
    receipt.add_argument("--linked", action="store_true", help="Use the catalog-link fixture")
    receipt.add_argument("--event-id", required=True)
    receipt.add_argument("--provider-id", required=True)
    receipt.add_argument("--kind", required=True, choices=("ACCEPTED", "DELIVERED", "DELAYED", "BOUNCED", "FAILED", "SUPPRESSED"))
    receipt.add_argument("--at", required=True, help="Provider timestamp in ISO format with an offset")
    args = parser.parse_args()
    if args.command == "preview":
        print(f"LIVE_TEST | {FIXTURE_ID}\n{FIXTURE['subject']}\n\n{FIXTURE['body']}")
        return
    url = database_url()
    linked = getattr(args, "linked", False)
    fixture_id = LINK_FIXTURE_ID if linked else FIXTURE_ID
    if args.rehearsal:
        url = rehearsal_url(url, link_rehearsal=linked)
    initialize_classroom(url)
    try:
        if args.command in {"invite", "approve", "send", "run-due", "record-event"}:
            require_approver()
        if args.command == "invite":
            if input("Did the classmate request this verification email? Type yes: ").strip() != "yes":
                raise ValueError("Classmate verification must be requested by the recipient.")
            persona = persona_for(args.days, args.orders, args.visits)
            print(invite(url, configured_mailer(), args.alias, getpass("Recipient email: "), persona))
        elif args.command == "confirm":
            if input("Classmate: type OPT IN to agree to one classroom email: ").strip() != "OPT IN":
                raise ValueError("Explicit opt-in is required.")
            confirm(url, args.alias, getpass("Code from inbox: "))
            print("Email verified and classroom opt-in recorded.")
        elif args.command == "approve":
            print(f"{FIXTURE['subject']}\n\n{FIXTURE['body']}\nRecipients: {', '.join(args.aliases)}")
            if input("Freeze this LIVE_TEST approval? Type APPROVE: ").strip() != "APPROVE":
                raise ValueError("Approval cancelled.")
            approve(url, args.aliases)
            print("Classroom test approved.")
        elif args.command == "send":
            print(send(url, configured_mailer(), args.alias))
        elif args.command == "opt-out":
            opt_out(url, args.alias)
            print("Opt-out applied if the alias was enrolled.")
        elif args.command == "record-reply":
            record_reply(url, args.alias, getpass("RECEIVED code from classmate's reply: "))
            print("Recipient reply confirmed.")
        elif args.command == "run-due":
            origin = public_origin() if linked else None
            if linked and origin is None:
                raise ValueError("Set MARKETLANE_RECIPIENT_URL before processing catalog-link jobs.")
            scope = "rehearsal" if args.rehearsal else "classmates"
            link_root = f"{origin}/r/{scope}" if origin else None
            mailer = configured_mailer()
            fixtures = link_routes(scope).values() if linked else (FIXTURE_ID,)
            while True:
                results = {}
                for selected_fixture in fixtures:
                    results.update(dispatch_due(url, mailer, fixture_id=selected_fixture, link_root=link_root))
                if results or not args.watch:
                    print(results or "No due classroom sends.", flush=True)
                if not args.watch:
                    break
                sleep(30)
        elif args.command == "record-event":
            from classroom_updates import record_delivery_event

            if linked:
                scope = "rehearsal" if args.rehearsal else "classmates"
                fixture_id = recipient_link_fixture(url, scope, args.alias)
            with connect(url) as db:
                attempt = db.execute("""
                    SELECT request_key FROM ml_classroom_deliveries WHERE fixture_id = %s AND alias = %s
                """, (fixture_id, args.alias)).fetchone()
            if not attempt:
                raise ValueError("No saved attempt for that alias and fixture.")
            print(record_delivery_event(url, source="operator", event_id=args.event_id, provider_id=args.provider_id,
                                        kind=args.kind, occurred_at=datetime.fromisoformat(args.at),
                                        request_key=attempt["request_key"]))
        else:
            with connect(url) as db:
                approval, recipients = status(db)
            print("LIVE_TEST |", FIXTURE_ID, "|", "approved" if approval else "awaiting approval")
            for recipient in recipients:
                consent = "opted out" if recipient["opted_out_at"] else (
                    "verified and opted in" if recipient["consented_at"] else "awaiting verification"
                )
                print(recipient["alias"], "|", consent, "|", recipient["status"] or "unapproved")
    except KeyboardInterrupt:
        print("Classroom queue worker stopped.")
    except ValueError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
