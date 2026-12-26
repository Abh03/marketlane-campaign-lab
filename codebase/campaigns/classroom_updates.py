"""Reconcile classroom attempts without repeating an uncertain send."""

import re
from datetime import datetime

from standardwebhooks.webhooks import Webhook, WebhookVerificationError

from classroom_delivery import audit
from draft_store import connect, lock_writes


RESEND_EVENT_TYPES = {
    "email.sent": "ACCEPTED", "email.delivered": "DELIVERED", "email.delivery_delayed": "DELAYED",
    "email.bounced": "BOUNCED", "email.failed": "FAILED", "email.suppressed": "SUPPRESSED",
}
OUTCOME_PRIORITY = {"DELAYED": 0, "DELIVERED": 1, "BOUNCED": 2, "FAILED": 3, "SUPPRESSED": 4}
RECEIPT_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


def record_delivery_event(url, *, source, event_id, provider_id, kind, occurred_at, request_key=None):
    if (source not in {"resend", "operator"} or kind not in RESEND_EVENT_TYPES.values()
            or not RECEIPT_ID.fullmatch(event_id) or not RECEIPT_ID.fullmatch(provider_id)
            or occurred_at.utcoffset() is None):
        raise ValueError("Use a supported event, receipt ID and timezone-aware timestamp.")
    with connect(url) as db:
        lock_writes(db)
        rows = db.execute("""
            SELECT request_key, alias, fixture_id, status, provider_name, provider_id, accepted_at,
                   delivery_outcome, outcome_at
            FROM ml_classroom_deliveries
            WHERE attempted_at IS NOT NULL
              AND (%(key)s::text IS NOT NULL AND request_key = %(key)s
                   OR %(key)s::text IS NULL AND provider_id = %(provider_id)s AND provider_name = 'resend')
        """, {"key": request_key, "provider_id": provider_id}).fetchall()
        if len(rows) != 1:
            return "UNMATCHED"
        delivery = rows[0]
        if delivery["provider_id"] not in (None, provider_id):
            return "UNMATCHED"
        if source == "resend" and delivery["provider_name"] != "resend":
            return "UNMATCHED"
        inserted = db.execute("""
            INSERT INTO ml_classroom_provider_events
                (source, event_id, request_key, provider_id, event_type, occurred_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (source, event_id) DO NOTHING
        """, (source, event_id, delivery["request_key"], provider_id, kind, occurred_at)).rowcount
        if not inserted:
            return "DUPLICATE"
        accepted = kind not in {"FAILED", "SUPPRESSED"}
        status = delivery["status"]
        if status != "REPLIED":
            if accepted:
                status = "ACCEPTED"
            elif status in {"IN_FLIGHT", "UNCERTAIN"} and not delivery["accepted_at"]:
                status = "REJECTED"
        outcome = delivery["delivery_outcome"]
        outcome_at = delivery["outcome_at"]
        if kind != "ACCEPTED" and (outcome is None or (
            (kind != "DELAYED" or outcome == "DELAYED")
            and (occurred_at, OUTCOME_PRIORITY[kind]) >= (outcome_at, OUTCOME_PRIORITY[outcome])
        )):
            outcome, outcome_at = kind, occurred_at
        db.execute("""
            UPDATE ml_classroom_deliveries
            SET provider_id = %s, status = %s, accepted_at = LEAST(accepted_at, %s),
                delivery_outcome = %s, outcome_at = %s
            WHERE request_key = %s
        """, (provider_id, status, occurred_at if accepted else None, outcome, outcome_at, delivery["request_key"]))
        audit(db, delivery["alias"], f"PROVIDER_{kind}", delivery["fixture_id"])
        return "RECORDED"


def resend_webhook(url, raw, headers, secret):
    try:
        payload = Webhook(secret).verify(raw, {
            "webhook-id": headers.get("svix-id", ""),
            "webhook-timestamp": headers.get("svix-timestamp", ""),
            "webhook-signature": headers.get("svix-signature", ""),
        })
    except (WebhookVerificationError, ValueError, TypeError) as error:
        raise PermissionError("Could not verify the Resend event.") from error
    try:
        kind = RESEND_EVENT_TYPES.get(payload["type"])
        if not kind:
            return "IGNORED"
        data = payload["data"]
        token = (data.get("tags") or {}).get("marketlane_attempt")
        if token is not None and (not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token)):
            raise ValueError("Invalid attempt tag.")
        provider_id = data["email_id"]
        if not isinstance(provider_id, str):
            raise ValueError("Invalid provider ID.")
        occurred_at = datetime.fromisoformat(payload["created_at"].replace("Z", "+00:00"))
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise ValueError("Invalid Resend delivery event.") from error
    return record_delivery_event(
        url, source="resend", event_id=headers["svix-id"], provider_id=provider_id, kind=kind,
        occurred_at=occurred_at, request_key=f"classroom-delivery/{token}" if token else None,
    )
