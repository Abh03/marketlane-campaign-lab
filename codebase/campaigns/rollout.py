"""Approve, process, or inspect a SIMULATED MarketLane rollout in PostgreSQL."""

import argparse
import json
import os
import random
import re
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
from getpass import getpass
from pathlib import Path
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from campaign_overlap import protected_membership
from draft_store import connect, database_url, lock_writes
from evaluate_experiment import VERSION as EVALUATOR_VERSION, save_or_verify_evaluation
from inspect_beauty_audience import SOURCE
from preview_campaign import render_preview
from register_experiment import EXPERIMENT_ID, digest, read_experiment
from simulate_experiment import POLICY, in_paise, registered_run_id, simulation_policy


SCHEMA = Path(__file__).with_name("rollout_schema.sql")
EMAIL_COST = POLICY["email"]["contact_cost_paise"]
IST = ZoneInfo("Asia/Kolkata")
JOB_ORDER = "ORDER BY CASE state WHEN 'RESERVED' THEN 0 ELSE 1 END, customer_id"


def local_timestamp(at):
    return at.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S")


def source_snapshot(source):
    connection = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("BEGIN")
    return closing(connection)


def require_clock(at):
    if at.utcoffset() is None:
        raise ValueError("Supply a lab timestamp with its UTC offset.")


def initialize_rollout(db):
    db.execute(SCHEMA.read_text(encoding="utf-8"))


def frozen_message(experiment, variant):
    plan, draft = experiment["plan"], experiment["draft_snapshot"]
    offer = plan.get("rollout_offer")
    if plan.get("test_offer"):
        test_offer = plan["test_offer"]
        offer = {"sku": test_offer["stock_example"]["sku"], "terms": test_offer["terms"]}
    if plan["offer_id"] != draft["offer_id"] or bool(offer) != bool(plan["offer_id"]):
        raise ValueError("The registered plan and draft must agree on the frozen offer.")
    if offer and (set(offer) != {"sku", "terms"} or offer["terms"]["offer_id"] != plan["offer_id"]):
        raise ValueError("The registered offer requires a SKU and matching catalog terms.")
    if plan.get("discount_test") and variant != plan["discount_test"]["offer_arm"]:
        offer = None
    if "personalization" in draft:
        preview = render_preview({"customer_id": "", "top_categories": "", "top_order_count": 0}, draft)
        message = {field: preview[f"{variant}_{field}"] for field in ("subject", "body")}
    else:
        message = {field: draft["variants"][variant][field] for field in ("subject", "body")}
    if (not message["subject"].strip() or not message["body"].strip()
            or len(message["subject"]) > 80 or len(message["body"]) > 240):
        raise ValueError("The registered variant has invalid copy.")
    return message, offer, digest([plan["draft_sha256"], variant, message, offer])


def approve_rollout(db, experiment_id, run_id, variant, budget_paise, at, *, approved_by=None):
    require_clock(at)
    if type(budget_paise) is not int or budget_paise < EMAIL_COST:
        raise ValueError("The approved budget must cover at least one contact.")
    lock_writes(db)
    report = save_or_verify_evaluation(db, run_id, verify_only=True)
    if report["experiment_id"] != experiment_id:
        raise ValueError("The simulation run belongs to a different experiment.")
    if report["mode"] != "SIMULATED" or variant not in report["qualifying_variants"]:
        raise ValueError("This variant did not qualify. The rollout remains on hold.")
    if at < datetime.fromisoformat(report["maturity_exclusive"]):
        raise ValueError("Approval must be at or after the registered maturity cutoff.")
    experiment = read_experiment(db, experiment_id)
    if experiment_id != EXPERIMENT_ID and run_id != registered_run_id(experiment):
        raise ValueError("Approve the registered simulation run for this campaign.")
    message, offer, version = frozen_message(experiment, variant)
    initialize_rollout(db)
    inserted = db.execute("""
        INSERT INTO ml_rollout_approvals
            (experiment_id, run_id, variant, message_version, plan_sha256, evaluation_sha256,
             approved_at, budget_paise, message, offer, approved_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (experiment_id) DO NOTHING RETURNING experiment_id
    """, (experiment_id, run_id, variant, version, report["plan_sha256"], digest(report), at,
          budget_paise, Jsonb(message), Jsonb(offer) if offer else None, approved_by)).fetchone()
    if not inserted:
        saved = db.execute("SELECT * FROM ml_rollout_approvals WHERE experiment_id = %s", (experiment_id,)).fetchone()
        if (saved["run_id"], saved["message_version"], saved["budget_paise"], saved["evaluation_sha256"],
                saved["approved_at"]) != (run_id, version, budget_paise, digest(report), at):
            raise ValueError("A different approval is already frozen for this rollout.")
        return version
    recipients = db.execute("""
        SELECT customer_id FROM ml_experiment_assignments WHERE experiment_id = %s AND arm = 'ROLLOUT'
    """, (experiment_id,)).fetchall()
    if not recipients:
        raise ValueError("The registered experiment has no rollout reserve.")
    with db.cursor() as cursor:
        cursor.executemany("""
            INSERT INTO ml_rollout_jobs (request_key, experiment_id, customer_id) VALUES (%s, %s, %s)
        """, [(digest([experiment_id, row["customer_id"], version]), experiment_id, row["customer_id"])
              for row in recipients])
    return version


def approve(url, run_id, variant, budget_paise, at):
    with connect(url) as db:
        return approve_rollout(db, EXPERIMENT_ID, run_id, variant, budget_paise, at)


def authoritative_runs(db):
    rows = db.execute("SELECT experiment_id, plan FROM ml_experiments").fetchall()
    approved = db.execute("SELECT run_id FROM ml_rollout_approvals").fetchall()
    return sorted({registered_run_id(row) for row in rows} | {row["run_id"] for row in approved})


def contact_check(db, lab, job, campaign_id, at, run_ids):
    customer = job["customer_id"]
    now, start = local_timestamp(at), local_timestamp(at - timedelta(days=7))
    consent = lab.execute("""
        SELECT consent_id, status, endpoint_alias, synthetic FROM channel_consents
        WHERE customer_id = ? AND channel = 'EMAIL' AND effective_at <= ?
    """, (customer, now)).fetchone()
    evidence = {"consent_id": consent["consent_id"] if consent else None}
    if not consent or consent["status"] != "OPTED_IN":
        return "EMAIL_CONSENT_REQUIRED", evidence
    if consent["synthetic"] != 1 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.test", consent["endpoint_alias"], re.I):
        return "INVALID_SIMULATED_ENDPOINT", evidence
    suppressed = lab.execute("""
        SELECT suppression_id FROM suppression_list
        WHERE customer_id = ? AND channel IN ('EMAIL', 'ALL') AND effective_at <= ?
        ORDER BY effective_at, suppression_id LIMIT 1
    """, (customer, now)).fetchone()
    if suppressed:
        return "SUPPRESSED", {**evidence, "suppression_id": suppressed["suppression_id"]}
    ticket = lab.execute("""
        SELECT ticket_id FROM support_tickets WHERE customer_id = ? AND opened_at <= ?
        AND (resolved_at IS NULL OR resolved_at > ? OR resolution_status IS NOT 'RESOLVED')
        ORDER BY opened_at, ticket_id LIMIT 1
    """, (customer, now, now)).fetchone()
    if ticket:
        return "OPEN_SUPPORT", {**evidence, "ticket_id": ticket["ticket_id"]}
    preferences = lab.execute("""
        SELECT quiet_start_hour, quiet_end_hour FROM customer_preferences
        WHERE customer_id = ? AND updated_at <= ?
    """, (customer, now)).fetchone()
    local = at.astimezone(IST)
    hour = local.hour
    if not preferences:
        return "QUIET_HOURS_UNKNOWN", evidence
    quiet_start, quiet_end = preferences
    evidence["quiet_hours"] = [quiet_start, quiet_end]
    if not (0 <= quiet_start <= 23 and 0 <= quiet_end <= 23) or quiet_start == quiet_end:
        return "QUIET_HOURS_UNKNOWN", evidence
    within_quiet = (quiet_start <= hour < quiet_end if quiet_start < quiet_end
                    else hour >= quiet_start or hour < quiet_end)
    if within_quiet:
        due = local.replace(hour=quiet_end, minute=0, second=0, microsecond=0)
        if due <= local:
            due += timedelta(days=1)
        evidence["scheduled_for"] = due.isoformat()
        return "QUIET_HOURS", evidence
    historical = lab.execute("""
        SELECT d.delivery_id, d.campaign_id, d.sent_at FROM campaign_deliveries d
        JOIN message_variants v USING (variant_id, campaign_id)
        WHERE d.customer_id = ? AND d.sent_at <= ? AND (d.campaign_id = ? OR (v.channel = 'EMAIL' AND d.sent_at >= ?))
        ORDER BY d.delivery_id
    """, (customer, now, campaign_id, start)).fetchall()
    events = db.execute("""
        SELECT e.event_id, e.event_type, x.plan->>'campaign_id' AS campaign_id
        FROM ml_simulation_events e JOIN ml_simulation_runs r USING (run_id) JOIN ml_experiments x USING (experiment_id)
        WHERE e.customer_id = %s AND e.run_id = ANY(%s) AND e.occurred_at <= %s AND (
            e.event_type = 'OPTED_OUT' OR (e.event_type = 'EMAIL_ATTEMPTED'
            AND (x.plan->>'campaign_id' = %s OR e.occurred_at >= %s)))
        ORDER BY e.run_id, e.event_id
    """, (customer, run_ids, at, campaign_id, at - timedelta(days=7))).fetchall()
    evidence["historical_delivery_ids"] = [row["delivery_id"] for row in historical]
    evidence["simulated_event_ids"] = [row["event_id"] for row in events]
    if any(row["event_type"] == "OPTED_OUT" for row in events):
        return "SIMULATED_OPT_OUT", evidence
    if (any(row["campaign_id"] == campaign_id for row in historical)
            or any(row["campaign_id"] == campaign_id for row in events)):
        return "PRIOR_EXPOSURE", evidence
    holds = db.execute("""
        SELECT j.request_key, x.plan->>'campaign_id' AS campaign_id, r.attempted_at
        FROM ml_rollout_jobs j JOIN ml_experiments x USING (experiment_id)
        LEFT JOIN ml_rollout_receipts r USING (request_key)
        WHERE j.customer_id = %s AND j.request_key <> %s AND
            (j.state = 'RESERVED' OR (r.attempted_at <= %s AND
                (r.attempted_at >= %s OR x.plan->>'campaign_id' = %s)))
        ORDER BY j.request_key
    """, (customer, job["request_key"], at, at - timedelta(days=7), campaign_id)).fetchall()
    evidence["rollout_contact_keys"] = [row["request_key"] for row in holds]
    if any(row["campaign_id"] == campaign_id and row["attempted_at"] is not None for row in holds):
        return "PRIOR_EXPOSURE", evidence
    if len(historical) + len(events) + len(holds) >= 2:
        return "FREQUENCY_CAP", evidence
    return None, evidence


def offer_check(db, lab, offer, key, at, evidence, run_ids, plan):
    if not offer:
        return None, 0
    terms = offer["terms"]
    offer_id, sku = terms["offer_id"], offer["sku"]
    evidence.update(offer_id=offer_id, sku=sku)
    current = lab.execute("SELECT * FROM offer_catalog WHERE offer_id = ?", (offer_id,)).fetchone()
    if not current or dict(current) != terms:
        return "OFFER_TERMS_CHANGED", 0
    now = local_timestamp(at)
    today = now[:10]
    if today < terms["valid_from"] or today > terms["valid_until"]:
        return "OFFER_OUTSIDE_VALID_DATES", 0
    if (not 0 <= terms["discount_pct"] <= 1 or min(terms["discount_cap_inr"], terms["min_basket_inr"],
            terms["shipping_subsidy_inr"], terms["budget_limit_inr"]) < 0):
        return "OFFER_TERMS_INVALID", 0
    product = lab.execute("SELECT category, list_price_inr FROM products WHERE sku = ? AND introduced_at <= ?",
                          (sku, now)).fetchone()
    if (not product or product["category"] != terms["category"]
            or product["list_price_inr"] < terms["min_basket_inr"]):
        return "OFFER_PRODUCT_INELIGIBLE", 0
    stock = lab.execute("""
        SELECT stock_id, available_pieces, as_of FROM product_inventory WHERE sku = ? AND as_of <= ?
        ORDER BY as_of DESC, stock_id LIMIT 1
    """, (sku, now)).fetchone()
    if not stock:
        return "OUT_OF_STOCK", 0
    evidence["stock_id"] = stock["stock_id"]
    stock_at = datetime.fromisoformat(stock["as_of"]).replace(tzinfo=IST)
    count = db.execute("""
        SELECT count(*) AS units FROM ml_rollout_jobs j LEFT JOIN ml_rollout_receipts r USING (request_key)
        WHERE j.stock_sku = %s AND j.request_key <> %s AND
            (j.state = 'RESERVED' OR r.attempted_at >= %s)
    """, (sku, key, stock_at)).fetchone()["units"]
    test_units = db.execute("""
        SELECT coalesce(sum((details->>'quantity')::int), 0) AS units FROM ml_simulation_events
        WHERE run_id = ANY(%s) AND event_type = 'PURCHASED' AND details->>'sku' = %s
          AND details ? 'offer_id' AND occurred_at BETWEEN %s AND %s
    """, (run_ids, sku, stock_at, at)).fetchone()["units"]
    count += test_units
    evidence["stock_available_before_reservations"] = stock["available_pieces"]
    evidence["stock_already_reserved_or_used"] = count
    if stock["available_pieces"] <= count:
        return "OUT_OF_STOCK", 0
    discount = Decimal(str(product["list_price_inr"])) * Decimal(str(terms["discount_pct"]))
    shipping = in_paise(terms["shipping_subsidy_inr"])
    subsidy = in_paise(min(discount, Decimal(str(terms["discount_cap_inr"])))) + shipping
    prior = lab.execute("""
        SELECT coalesce(sum(o.discount_inr), 0), count(*) FROM marketing_orders o
        JOIN campaign_deliveries d USING (delivery_id) JOIN message_variants v USING (variant_id, campaign_id)
        WHERE v.offer_id = ? AND o.placed_at <= ?
    """, (offer_id, now)).fetchone()
    used = db.execute("""
        SELECT coalesce(sum(subsidy_paise), 0) AS paise FROM ml_rollout_jobs
        WHERE request_key <> %s AND offer_id = %s AND state IN ('RESERVED', 'SIMULATED')
    """, (key, offer_id)).fetchone()["paise"]
    test_spend = db.execute("""
        WITH purchases AS (
            SELECT x.plan->>'campaign_id' AS campaign_id, e.details,
                   (e.details->>'discount_paise')::bigint +
                   coalesce((e.details->>'shipping_subsidy_paise')::bigint, %s) AS subsidy
            FROM ml_simulation_events e JOIN ml_simulation_runs r USING (run_id)
            JOIN ml_experiments x USING (experiment_id)
            JOIN ml_experiment_assignments a ON a.experiment_id = r.experiment_id AND a.customer_id = e.customer_id
            WHERE e.event_type = 'PURCHASED' AND e.run_id = ANY(%s) AND e.occurred_at <= %s AND a.arm IN ('A', 'B')
              AND (e.details->>'offer_id' = %s OR x.plan->'rollout_offer'->'terms'->>'offer_id' = %s)
        )
        SELECT coalesce(sum(subsidy), 0) AS paise,
               coalesce(sum(subsidy) FILTER (WHERE campaign_id = %s), 0) AS campaign_paise
        FROM purchases
    """, (shipping, run_ids, at, offer_id, offer_id, plan["campaign_id"])).fetchone()
    used = int(used) + in_paise(prior[0]) + int(test_spend["paise"]) + prior[1] * shipping
    cap = in_paise(terms["budget_limit_inr"])
    evidence.update(offer_budget_paise=cap, offer_budget_committed_paise=used, proposed_subsidy_paise=subsidy)
    if used + subsidy > cap:
        return "OFFER_BUDGET_EXHAUSTED", 0
    if plan.get("test_offer"):
        campaign_used = db.execute("""
            SELECT coalesce(sum(j.subsidy_paise), 0) AS paise FROM ml_rollout_jobs j
            JOIN ml_experiments x USING (experiment_id) WHERE j.request_key <> %s AND j.offer_id = %s
            AND x.plan->>'campaign_id' = %s AND j.state IN ('RESERVED', 'SIMULATED')
        """, (key, offer_id, plan["campaign_id"])).fetchone()["paise"]
        committed = int(campaign_used) + int(test_spend["campaign_paise"])
        campaign_cap = plan["test_offer"]["budget_paise"]
        evidence.update(campaign_subsidy_cap_paise=campaign_cap, campaign_subsidy_committed_paise=committed)
        if committed + subsidy > campaign_cap:
            return "CAMPAIGN_SUBSIDY_EXHAUSTED", 0
    return None, subsidy


def check_job(db, lab, approval, job, plan, at):
    if protection := protected_membership(db, job["experiment_id"], [job["customer_id"]], at):
        return "ACTIVE_CAMPAIGN_PROTECTION", protection, 0
    run_ids = authoritative_runs(db)
    reason, evidence = contact_check(db, lab, job, plan["campaign_id"], at, run_ids)
    if reason:
        return reason, evidence, 0
    reason, subsidy = offer_check(db, lab, approval["offer"], job["request_key"], at, evidence, run_ids, plan)
    if reason:
        return reason, evidence, 0
    used = int(db.execute("""
        SELECT coalesce(sum(cost_paise), 0) AS paise FROM ml_rollout_jobs
        WHERE experiment_id = %s AND request_key <> %s AND state IN ('RESERVED', 'SIMULATED')
    """, (job["experiment_id"], job["request_key"])).fetchone()["paise"])
    cap = approval["budget_paise"]
    evidence.update(approved_budget_paise=cap, budget_committed_paise=used, proposed_cost_paise=EMAIL_COST + subsidy)
    if used + EMAIL_COST + subsidy > cap:
        return "APPROVED_BUDGET_EXHAUSTED", evidence, 0
    return None, evidence, subsidy


def delivery_outcome(plan, request_key):
    _, policy = simulation_policy(plan)
    draw = random.Random(f"rollout-delivery-v1:{request_key}").random()
    return "BOUNCED" if draw < policy["email"]["bounce"] else "DELIVERED"


def advance(url, at, *, source=SOURCE, request_key=None, finalize=False, queued_only=False, experiment_id=EXPERIMENT_ID):
    """Commit one reservation or simulated receipt. Each call uses a new connection."""
    require_clock(at)
    with connect(url) as db:
        lock_writes(db)
        if not has_approvals_table(db):
            raise ValueError("No approved rollout. The reserve remains on hold.")
        approval = db.execute("SELECT * FROM ml_rollout_approvals WHERE experiment_id = %s",
                              (experiment_id,)).fetchone()
        if not approval:
            raise ValueError("No approved rollout. The reserve remains on hold.")
        # CLI workers may open a queue created before deferred jobs were introduced.
        if not db.execute("""
            SELECT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = 'ml_rollout_jobs'::regclass
                           AND attname = 'scheduled_for' AND NOT attisdropped) AS ready
        """).fetchone()["ready"]:
            initialize_rollout(db)
        if at < approval["approved_at"]:
            raise ValueError("Dispatch time precedes approval.")
        if request_key is None:
            states = ["QUEUED"] if queued_only else ["QUEUED", "RESERVED"]
            job = db.execute("""
                SELECT * FROM ml_rollout_jobs WHERE experiment_id = %s AND state = ANY(%s)
                  AND (scheduled_for IS NULL OR scheduled_for <= %s)
            """ + JOB_ORDER + " LIMIT 1", (experiment_id, states, at)).fetchone()
        else:
            job = db.execute("SELECT * FROM ml_rollout_jobs WHERE experiment_id = %s AND request_key = %s",
                             (experiment_id, request_key)).fetchone()
        if not job:
            return None
        key = job["request_key"]
        if job["state"] in {"BLOCKED", "SIMULATED"}:
            return key, job["state"]
        if job["scheduled_for"] and at < job["scheduled_for"]:
            return key, job["state"]
        if job["state"] == "RESERVED" and not finalize:
            return key, job["state"]
        latest = db.execute("SELECT max(checked_at) AS checked_at FROM ml_rollout_jobs WHERE experiment_id = %s",
                            (experiment_id,)).fetchone()["checked_at"]
        if latest and at < latest:
            raise ValueError("Dispatch time precedes a saved rollout checkpoint.")
        experiment = read_experiment(db, experiment_id)
        if (digest(experiment["plan"]) != approval["plan_sha256"]
                or digest(experiment["draft_snapshot"]) != experiment["plan"]["draft_sha256"]):
            raise ValueError("The approved experiment plan or draft changed.")
        decision = db.execute("""
            SELECT report FROM ml_experiment_evaluations WHERE run_id = %s AND evaluator_version = %s
        """, (approval["run_id"], EVALUATOR_VERSION)).fetchone()
        if not decision or digest(decision["report"]) != approval["evaluation_sha256"]:
            raise ValueError("The saved evaluation changed after rollout approval.")
        message, offer, version = frozen_message(experiment, approval["variant"])
        if (message, offer, version) != (approval["message"], approval["offer"], approval["message_version"]):
            raise ValueError("The rollout copy or offer differs from the approved version.")
        is_reserve = db.execute("""
            SELECT 1 FROM ml_experiment_assignments WHERE experiment_id = %s AND customer_id = %s AND arm = 'ROLLOUT'
        """, (experiment_id, job["customer_id"])).fetchone()
        if not is_reserve:
            raise ValueError("The queued customer is no longer in the registered reserve.")
        with source_snapshot(source) as lab:
            reason, evidence, subsidy = check_job(db, lab, approval, job, experiment["plan"], at)
            due = evidence.get("scheduled_for")
            state = "QUEUED" if due else "BLOCKED" if reason else "RESERVED"
            if not reason and job["state"] == "RESERVED":
                db.execute("INSERT INTO ml_rollout_receipts (request_key, attempted_at, outcome) VALUES (%s, %s, %s)",
                           (key, at, delivery_outcome(experiment["plan"], key)))
                state = "SIMULATED"
            reserved_at = None if reason else job["reserved_at"] or at
            offer = approval["offer"] if not reason else None
            db.execute("""
                UPDATE ml_rollout_jobs SET state = %s, checked_at = %s, reserved_at = %s, reason = %s,
                    cost_paise = %s, subsidy_paise = %s, offer_id = %s, stock_sku = %s, evidence = %s,
                    scheduled_for = %s
                WHERE request_key = %s
            """, (state, at, reserved_at, reason if not due else None, EMAIL_COST + subsidy if not reason else 0, subsidy,
                  offer["terms"]["offer_id"] if offer else None, offer["sku"] if offer else None, Jsonb(evidence),
                  due, key))
            db.commit()
        return key, state


def dispatch(url, at, *, limit, source=SOURCE, checkpoint_only=False, experiment_id=EXPERIMENT_ID):
    results = []
    for _ in range(limit):
        result = advance(url, at, source=source, queued_only=checkpoint_only, experiment_id=experiment_id)
        if result is None:
            break
        key, state = result
        if state == "RESERVED" and not checkpoint_only:
            key, state = advance(url, at, source=source, request_key=key, finalize=True, experiment_id=experiment_id)
        results.append({"request_key": key, "state": state})
    return results


def has_approvals_table(db):
    return db.execute("SELECT to_regclass('ml_rollout_approvals') IS NOT NULL AS ready").fetchone()["ready"]


def status(db, experiment_id=EXPERIMENT_ID):
    if has_approvals_table(db):
        approval = db.execute("SELECT * FROM ml_rollout_approvals WHERE experiment_id = %s",
                              (experiment_id,)).fetchone()
        if approval:
            jobs = db.execute("""
                SELECT state, reason, count(*) AS customers, sum(cost_paise) AS budget_committed_paise
                FROM ml_rollout_jobs WHERE experiment_id = %s GROUP BY state, reason ORDER BY state, reason
            """, (experiment_id,)).fetchall()
            return {"status": "APPROVED", "mode": "SIMULATED", "approval": approval, "jobs": jobs}
    return {"status": "HOLD", "mode": "SIMULATED"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="action", required=True)
    approval = subcommands.add_parser("approve", help="Approve a qualified treatment and queue the frozen reserve")
    approval.add_argument("--run-id", required=True)
    approval.add_argument("--variant", required=True, choices=("A", "B"))
    approval.add_argument("--budget-paise", required=True, type=int)
    approval.add_argument("--at", required=True, type=datetime.fromisoformat)
    worker = subcommands.add_parser("dispatch", help="Process simulated jobs, resuming saved reservations first")
    worker.add_argument("--limit", type=int, required=True)
    worker.add_argument("--at", required=True, type=datetime.fromisoformat)
    worker.add_argument("--checkpoint-only", action="store_true", help="Save reservations without dispatching")
    subcommands.add_parser("status", help="Read the saved approval and job counts")
    args = parser.parse_args()
    try:
        url = database_url()
        if args.action == "status":
            with connect(url) as db:
                db.execute("SET TRANSACTION READ ONLY")
                result = status(db)
        else:
            token = os.getenv("MARKETLANE_ROLLOUT_APPROVER_TOKEN", "")
            if len(token) < 16 or not secrets.compare_digest(token.encode(), getpass("Rollout approver token: ").encode()):
                raise ValueError("Valid local rollout approver credentials are required.")
            if args.action == "approve":
                result = {"message_version": approve(url, args.run_id, args.variant, args.budget_paise, args.at)}
            else:
                if args.limit < 1:
                    raise ValueError("Dispatch limit must be positive.")
                result = dispatch(url, args.at, limit=args.limit, checkpoint_only=args.checkpoint_only)
    except (ValueError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
