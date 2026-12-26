"""Measure reference rates from the official, synthetic email history."""

import sqlite3
from contextlib import closing
from copy import deepcopy
from datetime import datetime

from inspect_beauty_audience import SOURCE


HISTORICAL_VERSION = "historical-email-simulator-v2"
HISTORY_MODE = "OFFLINE_SYNTHETIC"
EMAIL_LIFT_ASSUMPTIONS = (0.01, 0.025, 0.05)
DEFAULT_EMAIL_LIFT = EMAIL_LIFT_ASSUMPTIONS[1]
RATE_LABELS = {
    "bounce": "Bounced / email attempts",
    "open": "Opened / delivered emails",
    "click_given_open": "Clicked after opening / opened emails",
    "opt_out": "Unsubscribed / delivered emails",
    "refund": "Refunded / fully observed purchases",
}

EMAIL_HISTORY = """
    SELECT d.delivery_id, d.campaign_id, d.sent_at, d.provider_status
    FROM campaign_deliveries d JOIN message_variants v USING (variant_id, campaign_id)
    WHERE v.channel = 'EMAIL' AND d.mode = :mode AND d.sent_at < :cutoff
"""


def fraction(numerator, denominator):
    if not 0 <= numerator <= denominator or denominator == 0:
        raise ValueError("Historical calibration requires a nonempty, consistent sample for every rate.")
    return {"numerator": numerator, "denominator": denominator, "rate": numerator / denominator}


def measure_email_history(cutoff, *, source=SOURCE):
    """Count unique attempts, responses and mature purchases before the feature cutoff."""
    instant = datetime.fromisoformat(cutoff)
    if instant.utcoffset() is not None:
        raise ValueError("Use the student pack's local cutoff without a UTC offset.")
    cutoff = instant.isoformat(sep=" ")
    parameters = {"mode": HISTORY_MODE, "cutoff": cutoff}
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        delivery = db.execute(f"""
            WITH email AS ({EMAIL_HISTORY}),
            observed AS (
                SELECT h.delivery_id, h.sent_at,
                       min(CASE WHEN e.event_type = 'OPENED' THEN e.event_time END) AS first_open,
                       max(CASE WHEN e.event_type = 'CLICKED' THEN e.event_time END) AS last_click,
                       max(e.event_type = 'UNSUBSCRIBED') AS unsubscribed
                FROM email h LEFT JOIN response_events e ON e.delivery_id = h.delivery_id
                    AND e.event_time >= h.sent_at AND e.event_time < datetime(h.sent_at, '+7 days')
                    AND e.event_time < :cutoff
                WHERE h.provider_status = 'DELIVERED' AND datetime(h.sent_at, '+7 days') <= :cutoff
                GROUP BY h.delivery_id, h.sent_at
            )
            SELECT (SELECT count(*) FROM email) AS attempts,
                   (SELECT count(*) FROM email WHERE provider_status = 'BOUNCED') AS bounced,
                   (SELECT count(DISTINCT campaign_id) FROM email) AS campaigns,
                   (SELECT min(sent_at) FROM email) AS first_attempt,
                   (SELECT max(sent_at) FROM email) AS last_attempt,
                   count(*) AS delivered_observed, count(first_open) AS opened,
                   count(CASE WHEN last_click >= first_open THEN 1 END) AS clicked_after_open,
                   count(CASE WHEN unsubscribed = 1 THEN 1 END) AS unsubscribed
            FROM observed
        """, parameters).fetchone()
        purchase = db.execute(f"""
            WITH email AS ({EMAIL_HISTORY}),
            mature AS (
                SELECT o.marketing_order_id, o.refund_inr, o.list_value_inr - o.discount_inr AS receipts,
                       EXISTS (SELECT 1 FROM response_events e WHERE e.delivery_id = o.delivery_id
                               AND e.event_type = 'REFUNDED' AND e.event_time >= o.placed_at
                               AND e.event_time < datetime(o.placed_at, '+14 days')
                               AND e.event_time < :cutoff) AS refund_observed
                FROM marketing_orders o JOIN email d USING (delivery_id)
                WHERE o.mode = :mode AND o.observation_complete = 1 AND o.placed_at >= d.sent_at
                    AND o.placed_at < datetime(d.sent_at, '+7 days')
                    AND datetime(o.placed_at, '+14 days') <= :cutoff
            )
            SELECT count(*) AS purchases,
                   count(CASE WHEN refund_inr > 0 AND refund_observed THEN 1 END) AS refunded,
                   count(CASE WHEN refund_inr > 0 AND refund_inr < receipts AND refund_observed THEN 1 END) AS partial,
                   count(CASE WHEN refund_inr > 0 AND NOT refund_observed THEN 1 END) AS unmatched_refunds
            FROM mature
        """, parameters).fetchone()
    return {
        "source": source.name, "mode": HISTORY_MODE, "channel": "EMAIL", "cutoff_exclusive": cutoff,
        "first_attempt": delivery["first_attempt"], "last_attempt": delivery["last_attempt"],
        "campaigns": delivery["campaigns"], "response_window_days": 7, "refund_observation_days": 14,
        "partial_refunds": purchase["partial"], "refunds_without_event_in_window": purchase["unmatched_refunds"],
        "rates": {
            "bounce": fraction(delivery["bounced"], delivery["attempts"]),
            "open": fraction(delivery["opened"], delivery["delivered_observed"]),
            "click_given_open": fraction(delivery["clicked_after_open"], delivery["opened"]),
            "opt_out": fraction(delivery["unsubscribed"], delivery["delivered_observed"]),
            "refund": fraction(purchase["refunded"], purchase["purchases"]),
        },
    }


def historical_policy(legacy, history, *, incremental_purchase=DEFAULT_EMAIL_LIFT):
    if not 0 <= incremental_purchase <= 0.10:
        raise ValueError("The historical policy expects a modeled email lift between 0% and 10%.")
    policy = deepcopy(legacy)
    for name in ("bounce", "open", "click_given_open", "opt_out"):
        policy["email"][name] = history["rates"][name]["rate"]
    policy["email"]["incremental_purchase"] = incremental_purchase
    policy["return"]["rate"] = history["rates"]["refund"]["rate"]
    policy["historical_calibration"] = deepcopy(history)
    return policy
