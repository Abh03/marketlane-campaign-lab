"""Versioned campaign drafts and staff review for the simulated email workspace."""

import csv
import re
from collections import Counter
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from psycopg.types.json import Jsonb

from draft_store import lock_writes
from generate_campaign_draft import NO_OFFER_CHECK
from inspect_beauty_audience import ASSIGNMENTS, SEGMENTATION, SOURCE
from marketing_questions import GROUP_NAMES
from preview_campaign import EXCLUSION_LABELS, REGISTRATION_CONTACTS_SQL
from register_experiment import digest
from rollout import source_snapshot
from simulate_experiment import in_paise
from staff import WRITERS, audit


RULE_VERSION = "email-lab-eligibility-v1"
EXTRA_OFFER_CLAIMS = re.compile(r"\b(save|off|percent|complimentary|promotion|voucher|bogo|half.price)\b", re.I)
EXTRA_REASONS = ("Invalid simulated email", "Duplicate simulated email", "Quiet hours or missing preferences")
LAB_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.test", re.I)
ACTIONS = {
    "REQUEST_REVIEW": {"MANAGER"}, "APPROVE": {"APPROVER"}, "REJECT": {"APPROVER"}, "SCHEDULE": {"MANAGER"},
}


class CampaignConflict(ValueError):
    pass


def initialize_campaigns(db):
    db.execute(Path(__file__).with_name("campaign_builder_schema.sql").read_text(encoding="utf-8"))


def audience_snapshot(lab, group_id):
    if group_id not in GROUP_NAMES:
        raise ValueError("Select a saved customer group.")
    with ASSIGNMENTS.open(encoding="utf-8-sig", newline="") as file:
        members = [row for row in csv.DictReader(file) if row["segment_id"] == group_id]
    runs = {row["run_id"] for row in members}
    if len(runs) != 1:
        raise ValueError("The selected group must belong to one saved segmentation run.")
    lab.execute("CREATE TEMP TABLE segment_membership (customer_id TEXT PRIMARY KEY, segment TEXT)")
    lab.executemany("INSERT INTO segment_membership VALUES (?, ?)", [(row["customer_id"], group_id) for row in members])
    lab.execute((SEGMENTATION / "customer_contact_snapshot.sql").read_text(encoding="utf-8"))
    contacts = {row["customer_id"]: row for row in lab.execute(REGISTRATION_CONTACTS_SQL)}
    valid = {key: row["endpoint_alias"].lower() for key, row in contacts.items()
             if row["lab_email"] and LAB_EMAIL.fullmatch(row["endpoint_alias"])}
    endpoints = Counter(valid.values())
    rows = []
    for row in lab.execute("SELECT * FROM customer_contact_snapshot ORDER BY customer_id"):
        reasons = [label for field, label in EXCLUSION_LABELS.items()
                   if (not row[field] if field == "email_opt_in" else row[field])]
        key = row["customer_id"]
        contact = contacts.get(key)
        if contact:
            if key not in valid:
                reasons.append(EXTRA_REASONS[0])
            elif endpoints[valid[key]] > 1:
                reasons.append(EXTRA_REASONS[1])
            if not contact["outside_quiet_hours"]:
                reasons.append(EXTRA_REASONS[2])
        rows.append({"customer_id": row["customer_id"], "reasons": reasons})
    timing = dict(lab.execute("SELECT key, value FROM metadata WHERE key IN ('experiment_start', 'timezone')"))
    return {"group_id": group_id, "segment_run_id": runs.pop(), "rule_version": RULE_VERSION,
            "starts_at": timing["experiment_start"], "timezone": timing["timezone"], "members": rows}


def eligible_count(audience):
    return sum(not row["reasons"] for row in audience["members"])


def amount(value):
    return f"{Decimal(str(value)).normalize():f}"


def terms_line(offer):
    rate = amount(Decimal(str(offer['discount_pct'])) * 100)
    date = datetime.fromisoformat(offer["valid_until"]).strftime("%d %b %Y")
    shipping = offer["shipping_subsidy_inr"]
    delivery = f" Shipping subsidy INR {amount(shipping)}." if shipping else ""
    return (f"Simulated offer. {rate}% off {offer['category']}, min INR {amount(offer['min_basket_inr'])}, "
            f"max INR {amount(offer['discount_cap_inr'])}. Valid through {date}.{delivery}")


def read_catalog(source=None):
    with source_snapshot(source or SOURCE) as lab:
        return [dict(row) for row in lab.execute("""
            SELECT * FROM offer_catalog WHERE offer_type = 'DISCOUNT' ORDER BY category, discount_pct, offer_id
        """)]


def offer_snapshot(lab, offer_id, starts_at):
    record = lab.execute("SELECT * FROM offer_catalog WHERE offer_id = ? AND offer_type = 'DISCOUNT'",
                         (offer_id,)).fetchone()
    if not record or not 0 < record["discount_pct"] <= 1 or min(record["discount_cap_inr"],
            record["min_basket_inr"], record["shipping_subsidy_inr"], record["budget_limit_inr"]) < 0:
        raise ValueError("Choose a valid discount from the student offer catalog.")
    if not record["valid_from"] <= starts_at[:10] <= record["valid_until"]:
        raise ValueError("The offer is outside its validity dates at the planned lab start.")
    stock = lab.execute("""
        SELECT i.stock_id, i.sku, i.available_pieces, i.as_of FROM products p
        JOIN product_inventory i USING (sku)
        WHERE p.category = ? AND p.list_price_inr >= ? AND p.introduced_at <= ?
        AND i.stock_id = (SELECT s.stock_id FROM product_inventory s WHERE s.sku = p.sku AND s.as_of <= ?
                          ORDER BY s.as_of DESC, s.stock_id LIMIT 1)
        AND i.available_pieces > 0 ORDER BY i.sku LIMIT 1
    """, (record["category"], record["min_basket_inr"], starts_at, starts_at)).fetchone()
    if not stock:
        raise ValueError("The catalog has no in-stock item that meets this offer's category and basket minimum.")
    historical = lab.execute("""
        SELECT COALESCE(SUM(o.discount_inr), 0), COUNT(*) FROM marketing_orders o
        JOIN campaign_deliveries d USING (delivery_id) JOIN message_variants v USING (variant_id, campaign_id)
        WHERE v.offer_id = ? AND o.placed_at <= ?
    """, (offer_id, starts_at)).fetchone()
    return {"terms": dict(record), "stock_example": dict(stock),
            "historical_subsidy_paise": in_paise(historical[0]) + historical[1] * in_paise(record["shipping_subsidy_inr"])}


def clean_text(value, label, limit):
    value = value.strip()
    if not value or len(value) > limit or not value.isprintable():
        raise ValueError(f"Enter {label} in plain text, up to {limit} characters.")
    return value


def validate_message(subject, body, arm):
    subject = clean_text(subject, f"the subject for {arm}", 80)
    body = clean_text(body, f"the body for {arm}", 240)
    if any(NO_OFFER_CHECK.search(text) or EXTRA_OFFER_CLAIMS.search(text) for text in (subject, body)):
        raise ValueError(f"Remove claims, amounts and links from variant {arm}. Catalog terms are added automatically.")
    return subject, body


def draft_snapshot(form, source=None):
    offer_scope = form.get("offer_scope", "shared")
    if offer_scope not in {"shared", "discount_test"}:
        raise ValueError("Choose how to apply the catalog offer.")
    discount_test = offer_scope == "discount_test"
    with source_snapshot(source or SOURCE) as lab:
        audience = audience_snapshot(lab, form.get("group_id", ""))
        offer_id = form.get("offer_id", "")
        offer = offer_snapshot(lab, offer_id, audience["starts_at"]) if offer_id else None
    if discount_test and not offer:
        raise ValueError("Choose a catalog discount for email B.")
    raw_budget = form.get("budget", "").strip()
    if raw_budget and not re.fullmatch(r"\d{1,9}(?:\.\d{1,2})?", raw_budget, re.ASCII):
        raise ValueError("Enter a budget in INR with up to two decimal places.")
    budget = in_paise(raw_budget) if raw_budget else 0
    if offer:
        terms = offer["terms"]
        minimum = in_paise(terms["discount_cap_inr"]) + in_paise(terms["shipping_subsidy_inr"])
        remaining = in_paise(terms["budget_limit_inr"]) - offer["historical_subsidy_paise"]
        if not max(1, minimum) <= budget <= remaining:
            raise ValueError(f"Enter a subsidy budget between INR {max(1, minimum) / 100:.2f} and {remaining / 100:.2f}.")
    elif budget:
        raise ValueError("A subsidy budget requires a catalog offer.")
    variants = {}
    for arm in ("A", "B"):
        subject, body = validate_message(form.get(f"subject_{arm}", ""), form.get(f"body_{arm}", ""), arm)
        rendered = f"{body} {terms_line(offer['terms'])}" if offer and (not discount_test or arm == "B") else body
        if len(rendered) > 240:
            raise ValueError(f"Shorten variant {arm} so the body and catalog terms fit in 240 characters.")
        variants[arm] = {"subject": subject, "body": rendered, "draft_body": body}
    base_fields = ("subject", "draft_body")
    if discount_test and any(variants["A"][field] != variants["B"][field] for field in base_fields):
        raise ValueError("Use the exact same subject and reminder body for A and B in a discount test.")
    if not discount_test and any(variants["A"][field].casefold() == variants["B"][field].casefold() for field in base_fields):
        raise ValueError("Give A and B different subjects and bodies.")
    content = {"name": clean_text(form.get("name", ""), "a campaign name", 80),
               "objective": clean_text(form.get("objective", ""), "an objective", 240),
               "mode": "SIMULATED", "channel": "EMAIL", "group_id": audience["group_id"],
               "segment_run_id": audience["segment_run_id"], "offer_id": offer_id or None,
               "offer": offer, "budget_paise": budget, "variants": variants}
    if discount_test:
        content["discount_test"] = True
    return content, audience


def campaign_version(db, campaign_id, revision=None):
    return db.execute("""
        SELECT v.*, COALESCE((SELECT jsonb_object_agg(a.action, jsonb_build_object('actor', a.actor,
            'recorded_at', a.recorded_at, 'detail', a.detail)) FROM ml_campaign_actions a
            WHERE (a.campaign_id, a.revision) = (v.campaign_id, v.revision)), '{}') AS actions
        FROM ml_campaign_versions v WHERE v.campaign_id = %s AND (%s::int IS NULL OR v.revision = %s)
        ORDER BY v.revision DESC LIMIT 1
    """, (campaign_id, revision, revision)).fetchone()


def campaign_state(version):
    for action, state in (("SCHEDULE", "Scheduled"), ("APPROVE", "Approved"), ("REJECT", "Rejected"),
                          ("REQUEST_REVIEW", "Awaiting approval")):
        if action in version["actions"]:
            return state
    return "Draft"


def list_campaigns(db):
    ids = db.execute("SELECT campaign_id FROM ml_campaigns ORDER BY created_at DESC").fetchall()
    return [campaign_version(db, row["campaign_id"]) for row in ids]


def lock_campaign(db, campaign_id, expected):
    row = db.execute("SELECT 1 FROM ml_campaigns WHERE campaign_id = %s FOR UPDATE", (campaign_id,)).fetchone()
    if not row:
        raise LookupError("Campaign not found.")
    saved = campaign_version(db, campaign_id)
    if saved["revision"] != expected:
        raise CampaignConflict("A newer revision is available. Open it and review the current draft.")
    return saved


def save_campaign(db, actor, content, *, campaign_id=None, expected=0, new_id=None):
    if actor["role"] not in WRITERS:
        raise PermissionError("Only an analyst or manager can save campaign copy.")
    if campaign_id:
        lock_campaign(db, campaign_id, expected)
    else:
        campaign_id = new_id or uuid4()
        db.execute("INSERT INTO ml_campaigns (campaign_id, created_by) VALUES (%s, %s)",
                   (campaign_id, actor["username"]))
    revision = expected + 1
    db.execute("""
        INSERT INTO ml_campaign_versions (campaign_id, revision, content, saved_by) VALUES (%s, %s, %s, %s)
    """, (campaign_id, revision, Jsonb(content), actor["username"]))
    audit(db, actor, "SAVE_CAMPAIGN", "ALLOWED", campaign_id=campaign_id, revision=revision)
    return campaign_id, revision


def budget_check(db, campaign_id, content):
    offer = content["offer"]
    if not offer:
        return
    other = db.execute("""
        WITH approved AS (
            SELECT DISTINCT ON (v.campaign_id) v.content FROM ml_campaign_versions v
            JOIN ml_campaign_actions a USING (campaign_id, revision)
            WHERE a.action = 'APPROVE' AND v.campaign_id <> %s
            ORDER BY v.campaign_id, v.revision DESC
        )
        SELECT coalesce(sum((content->>'budget_paise')::bigint), 0) AS paise
        FROM approved WHERE content->>'offer_id' = %s
    """, (campaign_id, content["offer_id"])).fetchone()["paise"]
    remaining = in_paise(offer["terms"]["budget_limit_inr"]) - offer["historical_subsidy_paise"] - other
    if content["budget_paise"] > remaining:
        raise CampaignConflict(f"The offer has INR {max(0, remaining) / 100:.2f} left after other campaign approvals.")


def campaign_action(db, actor, campaign_id, expected, action, *, note="", source=None):
    if actor["role"] not in ACTIONS[action]:
        raise PermissionError("Your staff role cannot do that.")
    if action == "APPROVE":
        lock_writes(db)
    saved = lock_campaign(db, campaign_id, expected)
    state = campaign_state(saved)
    needed = {"REQUEST_REVIEW": "Draft", "APPROVE": "Awaiting approval", "REJECT": "Awaiting approval",
              "SCHEDULE": "Approved"}[action]
    if state != needed:
        raise CampaignConflict(f"This action requires a campaign in the {needed.lower()} state.")
    content = saved["content"]
    if action in {"APPROVE", "REJECT"}:
        requester = saved["actions"]["REQUEST_REVIEW"]["actor"]
        if actor["username"] in {saved["saved_by"], requester}:
            raise PermissionError("Another staff member must review this campaign.")
    if action in {"REQUEST_REVIEW", "APPROVE"}:
        with source_snapshot(source or SOURCE) as lab:
            audience = audience_snapshot(lab, content["group_id"])
            offer = offer_snapshot(lab, content["offer_id"], audience["starts_at"]) if content["offer_id"] else None
        if not eligible_count(audience):
            raise ValueError("There are no eligible customers in this audience.")
        if audience["segment_run_id"] != content["segment_run_id"] or offer != content["offer"]:
            raise CampaignConflict("The saved audience or offer changed. Create a new revision for review.")
        detail = {"content_sha256": digest(content), "audience_sha256": digest(audience)}
        if action == "REQUEST_REVIEW":
            detail["audience"] = audience
        else:
            requested = saved["actions"]["REQUEST_REVIEW"]["detail"]
            if detail != {key: requested[key] for key in detail}:
                raise CampaignConflict("Eligibility changed after review was requested. Submit a new revision.")
            budget_check(db, campaign_id, content)
    elif action == "REJECT":
        detail = {"note": clean_text(note, "a reason for returning the draft", 240)}
    else:
        frozen = saved["actions"]["REQUEST_REVIEW"]["detail"]["audience"]
        detail = {"starts_at": frozen["starts_at"], "timezone": frozen["timezone"], "mode": "SIMULATED"}
    db.execute("INSERT INTO ml_campaign_actions (campaign_id, revision, action, actor, detail) VALUES (%s, %s, %s, %s, %s)",
               (campaign_id, expected, action, actor["username"], Jsonb(detail)))
    audit(db, actor, action, "ALLOWED", campaign_id=campaign_id, revision=expected)
