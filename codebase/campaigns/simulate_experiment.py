"""Run the registered MarketLane experiment on simulated customers."""

import argparse
import csv
import hashlib
import json
import random
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from psycopg.types.json import Jsonb

from campaign_overlap import protected_membership
from draft_store import connect, database_url, lock_writes
from historical_rates import HISTORICAL_VERSION
from inspect_beauty_audience import SEGMENT_OUTPUT, SOURCE, segment_profile_path
from preview_campaign import read_audience
from register_experiment import AllocationMismatch, EXPERIMENT_ID, digest, read_experiment, verify


VERSION = "repeat-buyer-simulator-v1"
SEED = 105
BASELINE_RUN = "sim-7c0f55f1ba8f143f"
POLICY = {
    "organic": {"base": .04, "recent_order": .035, "orders_90d_each": .01,
                "max_orders_counted": 4, "recent_session_each": .003, "max_sessions_counted": 5},
    "email": {"bounce": .03, "open": .30, "click_given_open": .24, "opt_out": .008,
              "incremental_purchase": .025, "category_bonus": .012, "angle_bonus": .014,
              "language_mismatch_factor": .75, "channel_mismatch_factor": .90,
              "off_preferred_hour_factor": .90, "fatigue_per_contact": .15,
              "fatigue_lookback_days": 60, "contact_cost_paise": 8},
    "return": {"rate": .07, "min_delay_days": 1, "max_delay_days": 10, "type": "full"},
    "purchase": {"quantity": 1, "discount_paise": 0, "max_purchases_per_customer": 1},
}
PURCHASE_EVENTS = {"PURCHASED", "REFUNDED"}


def in_paise(value):
    return int((Decimal(str(value)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def simulation_policy(plan):
    version = plan.get("simulation_version", VERSION)
    if version == VERSION:
        policy = POLICY
    elif version == HISTORICAL_VERSION:
        policy = plan.get("simulation_policy")
        if not policy or "historical_calibration" not in policy:
            raise ValueError("The registered experiment is missing its historical policy snapshot.")
    else:
        raise ValueError("This simulator does not recognize the registered policy version.")
    if plan.get("simulation_policy_sha256", digest(POLICY)) != digest(policy):
        raise ValueError("The simulation policy differs from the one registered for this experiment.")
    return version, policy


def load_inputs(experiment, *, policy=None):
    plan = experiment["plan"]
    if policy is None:
        _, policy = simulation_policy(plan)
    run = json.loads((SEGMENT_OUTPUT / "segment_run.json").read_text(encoding="utf-8"))
    profile_path = segment_profile_path()
    if (run["run_id"] != plan["audience"]["segment_run_id"]
            or hashlib.sha256(profile_path.read_bytes()).hexdigest() != run["input_sha256"]):
        raise ValueError("The Phase 1 profile export does not match the registered segmentation.")
    with profile_path.open(encoding="utf-8-sig", newline="") as file:
        profiles = {row["customer_id"]: row for row in csv.DictReader(file)}
    if "campaign_revision" in plan:
        from campaign_builder import audience_snapshot

        with closing(sqlite3.connect(SOURCE.as_uri() + "?mode=ro", uri=True)) as lab:
            lab.row_factory = sqlite3.Row
            audience = audience_snapshot(lab, plan["audience"]["segment_id"])
        if audience["segment_run_id"] != plan["audience"]["segment_run_id"]:
            raise ValueError("The current contact screen uses a different segmentation run.")
        dispatchable = {row["customer_id"] for row in audience["members"] if not row["reasons"]}
    else:
        audience, _, _ = read_audience(plan["audience"], registration=True)
        dispatchable = {row["customer_id"] for row in audience}
    start = datetime.fromisoformat(plan["eligible_as_of"]).replace(tzinfo=None)
    cutoff = plan["feature_cutoff_exclusive"]
    with closing(sqlite3.connect(SOURCE.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        preferences = {customer: (language, channel, hour) for customer, language, channel, hour in db.execute("""
            SELECT customer_id, preferred_language, preferred_channel, preferred_send_hour
            FROM customer_preferences WHERE updated_at < ?
        """, (cutoff,))}
        recent_sends = dict(db.execute("""
            SELECT d.customer_id, COUNT(*) FROM campaign_deliveries d
            JOIN message_variants v USING (variant_id)
            WHERE v.channel = 'EMAIL' AND d.sent_at >= ? AND d.sent_at < ?
            GROUP BY d.customer_id
        """, ((start - timedelta(days=policy["email"]["fatigue_lookback_days"])).isoformat(sep=" "), cutoff)))
        products = []
        for sku, category, price, cogs, fulfilment, handling, recovery in db.execute("""
            SELECT p.sku, p.category, p.list_price_inr, e.unit_cogs_inr,
                   e.fulfilment_cost_inr, e.return_handling_inr, e.cogs_recovery_fraction
            FROM products p JOIN product_economics e USING (sku)
            WHERE p.introduced_at < ? AND e.valid_from <= ? AND EXISTS (
                SELECT 1 FROM product_inventory i WHERE i.sku = p.sku
                AND i.as_of = (SELECT MAX(v.as_of) FROM product_inventory v
                               WHERE v.sku = p.sku AND v.as_of <= ?)
                AND i.available_pieces > 0
            )
            ORDER BY p.sku
        """, (cutoff, start.isoformat(sep=" "), start.isoformat(sep=" "))):
            products.append({
                "sku": sku, "category": category, "gross_paise": in_paise(price),
                "cogs_paise": in_paise(cogs), "fulfilment_paise": in_paise(fulfilment),
                "handling_paise": in_paise(handling), "recoverable_cogs_paise": in_paise(
                    Decimal(str(cogs)) * Decimal(str(recovery))
                ),
            })
        offer = plan.get("test_offer")
        if offer:
            sku = offer["stock_example"]["sku"]
            with closing(db.cursor()) as cursor:
                cursor.row_factory = sqlite3.Row
                terms = cursor.execute("SELECT * FROM offer_catalog WHERE offer_id = ?",
                                       (offer["terms"]["offer_id"],)).fetchone()
                stock = cursor.execute("""
                    SELECT stock_id, sku, available_pieces, as_of FROM product_inventory WHERE sku = ? AND as_of <= ?
                    ORDER BY as_of DESC, stock_id LIMIT 1
                """, (sku, start.isoformat(sep=" "))).fetchone()
            if (not terms or dict(terms) != offer["terms"] or not stock or dict(stock) != offer["stock_example"]
                    or not any(item["sku"] == sku for item in products)):
                raise ValueError("The approved offer or stock changed. Review a new campaign revision before simulating.")
    if not products:
        raise ValueError("The lab has no available products with known economics.")
    return profiles, dispatchable, preferences, recent_sends, products


def message_angle(template):
    text = f"{template['subject']} {template['body']}".lower()
    if any(word in text for word in ("refresh", "restock", "replenish", "keep them on hand")):
        return "replenishment"
    if any(word in text for word in ("explore", "discover", "browse")):
        return "discovery"
    return "neutral"


def probabilities(inputs, start_hour, *, policy=POLICY):
    organic, email = policy["organic"], policy["email"]
    baseline = (organic["base"] + organic["recent_order"] * (inputs["days_since_order"] <= 30)
                + organic["orders_90d_each"] * min(inputs["orders_90d"], organic["max_orders_counted"])
                + organic["recent_session_each"] * min(inputs["sessions_90d"], organic["max_sessions_counted"]))
    fatigue = 1 / (1 + email["fatigue_per_contact"] * inputs["prior_emails"])
    attention = fatigue
    if inputs["language"] not in ("", "English"):
        attention *= email["language_mismatch_factor"]
    if inputs["channel_preference"] not in ("", "EMAIL"):
        attention *= email["channel_mismatch_factor"]
    if inputs["preferred_hour"] not in (None, start_hour):
        attention *= email["off_preferred_hour_factor"]
    angle_matches = (
        (inputs["angle"] == "replenishment" and inputs["orders_90d"] >= 2)
        or (inputs["angle"] == "discovery" and inputs["sessions_90d"] >= 3)
    )
    lift = email["incremental_purchase"] + email["category_bonus"] * bool(inputs["category"])
    lift += email["angle_bonus"] * angle_matches
    if "discount_purchase_bonus" in inputs:
        lift += inputs["discount_purchase_bonus"]
    can_send = inputs["can_send"]
    result = {
        "organic_purchase": baseline, "bounce_if_attempted": email["bounce"] if can_send else 0,
        "open_if_delivered": email["open"] * attention if can_send else 0,
        "click_if_opened": email["click_given_open"] if can_send else 0,
        "opt_out_if_delivered": email["opt_out"] / fatigue if can_send else 0,
        "extra_purchase_if_delivered": lift * attention if can_send else 0,
        "refund_if_purchased": policy["return"]["rate"],
    }
    if not all(0 <= value <= 1 for value in result.values()):
        raise ValueError("Simulation probabilities must be between zero and one.")
    return result


def redeem_offer(offer, item, when):
    if not offer or offer["units"] <= 0 or item["sku"] != offer["sku"]:
        return 0, 0
    terms = offer["terms"]
    if (not terms["valid_from"] <= when.date().isoformat() <= terms["valid_until"]
            or item["category"] != terms["category"] or item["gross_paise"] < in_paise(terms["min_basket_inr"])):
        return 0, 0
    percentage = Decimal(str(terms["discount_pct"]))
    discount = min(in_paise(Decimal(item["gross_paise"]) * percentage / 100), in_paise(terms["discount_cap_inr"]))
    shipping = in_paise(terms["shipping_subsidy_inr"])
    if discount + shipping > offer["budget_paise"]:
        return 0, 0
    offer["units"] -= 1
    offer["budget_paise"] -= discount + shipping
    return discount, shipping


def simulate_customer(assignment, inputs, products, start, end, seed, *, experiment_id=EXPERIMENT_ID, offer=None,
                      policy=POLICY, matched_item=None):
    customer_id = assignment["customer_id"]
    chance = probabilities(inputs, start.hour, policy=policy)
    window_minutes = int((end - start).total_seconds() / 60)
    events = []

    def rng(purpose):
        # Keep the same draws across rate policies, so a sensitivity check isolates rate changes.
        return random.Random(f"{VERSION}:{experiment_id}:{seed}:{customer_id}:{purpose}")

    def event(kind, when, details, purchase=None):
        row = {
            "event_id": f"{customer_id}:{kind.lower()}", "customer_id": customer_id,
            "event_type": kind, "occurred_at": when.astimezone(timezone.utc).isoformat(),
            "purchase_event_id": purchase, "details": details,
        }
        events.append(row)
        return row["event_id"]

    induced = False
    delivery_at = opt_out_at = None
    if assignment["arm"] in {"A", "B"}:
        if not inputs["can_send"]:
            event("SEND_BLOCKED", start, {"reason": "failed lab eligibility recheck"})
        else:
            event("EMAIL_ATTEMPTED", start, {"cost_paise": policy["email"]["contact_cost_paise"]})
            if rng("bounce").random() < chance["bounce_if_attempted"]:
                event("BOUNCED", start + timedelta(minutes=1), {})
            else:
                delivery_at = start + timedelta(minutes=1)
                event("DELIVERED", delivery_at, {})
                if rng("open").random() < chance["open_if_delivered"]:
                    event("OPENED", start + timedelta(minutes=60), {})
                    if rng("click").random() < chance["click_if_opened"]:
                        event("CLICKED", start + timedelta(minutes=65), {})
                opted_out = rng("opt-out").random() < chance["opt_out_if_delivered"]
                if opted_out:
                    opt_out_at = start + timedelta(hours=8)
                    event("OPTED_OUT", opt_out_at, {})
                induced = not opted_out and rng("incremental").random() < chance["extra_purchase_if_delivered"]

    organic = rng("organic").random() < chance["organic_purchase"]
    if organic or induced:
        earliest = 0 if organic else 9 * 60
        when = start + timedelta(minutes=rng("purchase-time").randrange(earliest, window_minutes))
        if matched_item is None:
            matching = [p for p in products if p["category"] == inputs["category"]]
            if offer and induced and not organic:
                matching = [p for p in products if p["sku"] == offer["sku"]]
            item = rng("item").choice(matching or products)
            can_redeem = not organic
        else:
            item = matched_item
            can_redeem = delivery_at is not None and delivery_at < when and (opt_out_at is None or when < opt_out_at)
        discount, shipping = (redeem_offer(offer, item, when) if can_redeem else (0, 0))
        purchase = event("PURCHASED", when, {
            "origin": "organic" if organic else "modeled_email_effect",
            "sku": item["sku"], "quantity": policy["purchase"]["quantity"],
            "gross_paise": item["gross_paise"], "discount_paise": policy["purchase"]["discount_paise"] + discount,
            "cogs_paise": item["cogs_paise"], "fulfilment_paise": item["fulfilment_paise"] + shipping,
            **({"offer_id": offer["terms"]["offer_id"], "shipping_subsidy_paise": shipping} if discount or shipping else {}),
        })
        net_receipts = item["gross_paise"] - discount
        if net_receipts > 0 and rng("return").random() < chance["refund_if_purchased"]:
            returns = policy["return"]
            delay = rng("refund-delay").randint(returns["min_delay_days"], returns["max_delay_days"])
            event("REFUNDED", when + timedelta(days=delay), {
                "refund_paise": net_receipts, "recovered_cogs_paise": item["recoverable_cogs_paise"],
                "return_handling_paise": item["handling_paise"],
            }, purchase)
    return {"customer_id": customer_id, "inputs": inputs, "probabilities": chance}, events


def simulate(experiment, assignments, source, seed, *, policy=None):
    profiles, dispatchable, preferences, recent_sends, products = source
    plan = experiment["plan"]
    if policy is None:
        _, policy = simulation_policy(plan)
    start = datetime.fromisoformat(plan["eligible_as_of"])
    end = datetime.fromisoformat(plan["purchase_window_end_exclusive"])
    templates = experiment["draft_snapshot"]["variants"]
    experiment_id = experiment.get("experiment_id", EXPERIMENT_ID)
    approved_offer = plan.get("test_offer")
    offer = None
    if approved_offer:
        stock = approved_offer["stock_example"]
        offer = {"terms": approved_offer["terms"], "sku": stock["sku"],
                 "units": stock["available_pieces"], "budget_paise": approved_offer["budget_paise"]}
    discount_test = plan.get("discount_test")
    matched_item = next(item for item in products if item["sku"] == discount_test["sku"]) if discount_test else None
    traces, events = [], []
    for assignment in sorted(assignments, key=lambda row: row["customer_id"]):
        customer_id, arm = assignment["customer_id"], assignment["arm"]
        if arm == "ROLLOUT":
            continue
        profile = profiles[customer_id]
        language, channel, hour = preferences.get(customer_id, ("", "", None))
        inputs = {
            "arm": arm, "days_since_order": float(profile["days_since_last_delivered_order"]),
            "orders_90d": int(profile["delivered_orders_90d"]), "sessions_90d": int(profile["sessions_90d"]),
            "language": language, "channel_preference": channel, "preferred_hour": hour,
            "prior_emails": recent_sends.get(customer_id, 0), "category": assignment["category"],
            "angle": message_angle(templates["A" if discount_test else arm]) if arm in templates else "none",
            "can_send": arm in templates and customer_id in dispatchable,
        }
        arm_offer = offer
        if discount_test:
            arm_offer = offer if arm == discount_test["offer_arm"] else None
            if arm_offer:
                inputs["discount_purchase_bonus"] = discount_test["extra_discount_purchase_chance"]
        trace, customer_events = simulate_customer(assignment, inputs, products, start, end, seed,
                                                   experiment_id=experiment_id, offer=arm_offer, policy=policy,
                                                   matched_item=matched_item)
        traces.append(trace)
        events.extend(customer_events)
    return traces, sorted(events, key=lambda row: (row["occurred_at"], row["event_id"]))


def check_results(plan, assignments, traces, events):
    arms = {row["customer_id"]: row["arm"] for row in assignments if row["arm"] != "ROLLOUT"}
    actual = {row["customer_id"]: row["inputs"].get("arm", "UNKNOWN") for row in traces}
    if actual != arms or len(traces) != len(arms):
        observed = Counter(row["inputs"].get("arm", "UNKNOWN") for row in traces)
        raise AllocationMismatch(
            "simulation customer records", Counter(arms.values()), observed,
            missing=len(arms.keys() - actual.keys()),
            unexpected=len(actual.keys() - arms.keys()) + len(traces) - len(actual),
            changed=sum(actual[customer] != arms[customer] for customer in arms.keys() & actual.keys()),
        )
    start = datetime.fromisoformat(plan["eligible_as_of"])
    end = datetime.fromisoformat(plan["purchase_window_end_exclusive"])
    seen = {}
    discount_test = plan.get("discount_test")
    deliverable = set()
    redemptions = subsidy = 0
    for row in events:
        kind, when = row["event_type"], datetime.fromisoformat(row["occurred_at"])
        customer_id = row["customer_id"]
        if row["event_id"] in seen or customer_id not in arms or when < start:
            raise ValueError("Invalid or duplicate event.")
        if arms[customer_id] == "CONTROL" and kind not in PURCHASE_EVENTS:
            raise ValueError("Control customers cannot have email events.")
        if kind == "PURCHASED" and (when >= end or
                (arms[customer_id] == "CONTROL" and row["details"]["origin"] != "organic")):
            raise ValueError("Purchase is outside its window or invalid for control.")
        if discount_test:
            if kind == "DELIVERED":
                deliverable.add(customer_id)
            elif kind == "OPTED_OUT":
                deliverable.discard(customer_id)
            elif kind == "PURCHASED":
                details = row["details"]
                if details["sku"] != discount_test["sku"]:
                    raise ValueError("A discount comparison must use one matched item.")
                amount = details["discount_paise"] + details.get("shipping_subsidy_paise", 0)
                if amount or details.get("offer_id"):
                    terms = plan["test_offer"]["terms"]
                    if (arms[customer_id] != discount_test["offer_arm"] or customer_id not in deliverable
                            or details.get("offer_id") != terms["offer_id"]
                            or details["gross_paise"] < in_paise(terms["min_basket_inr"])
                            or not terms["valid_from"] <= when.astimezone(start.tzinfo).date().isoformat() <= terms["valid_until"]
                            or not 0 < amount <= in_paise(terms["discount_cap_inr"] + terms["shipping_subsidy_inr"])):
                        raise ValueError("Unexpected redemption outside the approved discount treatment.")
                    redemptions += 1
                    subsidy += amount
        if kind == "REFUNDED":
            purchase = seen.get(row["purchase_event_id"])
            if (not purchase or purchase["event_type"] != "PURCHASED"
                    or purchase["customer_id"] != customer_id or purchase["occurred_at"] >= row["occurred_at"]
                    or not 0 < row["details"]["refund_paise"] <=
                    purchase["details"]["gross_paise"] - purchase["details"]["discount_paise"]):
                raise ValueError("Refund must follow a matching purchase and stay within its receipts.")
        seen[row["event_id"]] = row
    if discount_test and (redemptions > plan["test_offer"]["stock_example"]["available_pieces"]
                          or subsidy > plan["test_offer"]["budget_paise"]):
        raise ValueError("Discount redemptions exceed the frozen stock or subsidy budget.")


def persist(url, run_id, seed, input_hash, traces, events, *, outcomes_through_exclusive, experiment_id=EXPERIMENT_ID,
            policy_version=VERSION, policy=POLICY):
    if outcomes_through_exclusive.utcoffset() is None:
        raise ValueError("Outcome coverage requires a timestamp with a time zone.")
    results_hash = digest([traces, events])
    with connect(url) as db:
        lock_writes(db)
        db.execute(Path(__file__).with_name("simulation_schema.sql").read_text(encoding="utf-8"))
        existing = db.execute("""
            SELECT experiment_id, seed, input_sha256, results_sha256, outcomes_through_exclusive, policy_version, policy
            FROM ml_simulation_runs WHERE run_id = %s
        """, (run_id,)).fetchone()
        if existing:
            coverage = existing["outcomes_through_exclusive"]
            if (existing["experiment_id"] != experiment_id or existing["seed"] != seed
                    or existing["policy_version"] != policy_version or existing["policy"] != policy
                    or existing["input_sha256"] != input_hash or existing["results_sha256"] != results_hash
                    or coverage is not None and coverage != outcomes_through_exclusive):
                raise ValueError("The replay differs from the existing run.")
            if coverage is None:
                if read_saved_results(db, run_id) != (traces, events):
                    raise ValueError("Stored traces or events differ from the verified replay.")
                db.execute("""
                    UPDATE ml_simulation_runs SET outcomes_through_exclusive = %s WHERE run_id = %s
                """, (outcomes_through_exclusive, run_id))
            return
        attempts = defaultdict(list)
        for row in events:
            if row["event_type"] == "EMAIL_ATTEMPTED":
                attempts[row["occurred_at"]].append(row["customer_id"])
        for at, customers in attempts.items():
            if conflict := protected_membership(db, experiment_id, customers, datetime.fromisoformat(at)):
                raise ValueError(
                    f"Simulation paused. Experiment {conflict['experiment_id']} protects customers in "
                    f"its {conflict['arm'].lower()} group at the planned send time."
                )
        db.execute("""
            INSERT INTO ml_simulation_runs
                (run_id, experiment_id, mode, policy_version, seed, policy, input_sha256, results_sha256,
                 outcomes_through_exclusive)
            VALUES (%s, %s, 'SIMULATED', %s, %s, %s, %s, %s, %s)
        """, (run_id, experiment_id, policy_version, seed, Jsonb(policy), input_hash, results_hash, outcomes_through_exclusive))
        with db.cursor() as cursor:
            cursor.executemany("INSERT INTO ml_simulation_customers VALUES (%s, %s, %s, %s, %s)", [
                (run_id, experiment_id, row["customer_id"], Jsonb(row["inputs"]), Jsonb(row["probabilities"]))
                for row in traces
            ])
            cursor.executemany("INSERT INTO ml_simulation_events VALUES (%s, %s, %s, %s, %s, %s, %s)", [
                (run_id, row["event_id"], row["customer_id"], row["event_type"], row["occurred_at"],
                 row["purchase_event_id"], Jsonb(row["details"])) for row in events
            ])


def read_saved_results(db, run_id):
    stored_traces = db.execute("""
        SELECT customer_id, inputs, probabilities FROM ml_simulation_customers
        WHERE run_id = %s ORDER BY customer_id
    """, (run_id,)).fetchall()
    stored_events = db.execute("""
        SELECT event_id, customer_id, event_type, occurred_at, purchase_event_id, details
        FROM ml_simulation_events WHERE run_id = %s ORDER BY occurred_at, event_id
    """, (run_id,)).fetchall()
    for row in stored_events:
        row["occurred_at"] = row["occurred_at"].astimezone(timezone.utc).isoformat()
    return stored_traces, stored_events


def verify_saved(url, run_id, traces, events):
    with connect(url) as db:
        stored_traces, stored_events = read_saved_results(db, run_id)
    if (stored_traces, stored_events) != (traces, events):
        raise ValueError("PostgreSQL traces or events differ from the verified replay.")


def summarize(plan, traces, events):
    maturity = datetime.fromisoformat(plan["refund_maturity_end_exclusive"])
    arms = {row["customer_id"]: row["inputs"]["arm"] for row in traces}
    totals = defaultdict(Counter)
    for arm in arms.values():
        totals[arm]["assigned"] += 1
    for event in events:
        totals[arms[event["customer_id"]]][event["event_type"]] += 1
        if event["event_type"] == "REFUNDED" and datetime.fromisoformat(event["occurred_at"]) < maturity:
            totals[arms[event["customer_id"]]]["mature_refunds"] += 1
    for arm in ("A", "B", "CONTROL"):
        counts = totals[arm]
        print(f"{arm}: {counts['assigned']} assigned, {counts['PURCHASED']} bought, "
              f"{counts['mature_refunds']} refunded by maturity, "
              f"{counts['PURCHASED'] - counts['mature_refunds']} retained")
    print("Event totals:", dict(sorted(Counter(row["event_type"] for row in events).items())))


def registered_run_id(experiment):
    if experiment["experiment_id"] == EXPERIMENT_ID:
        return BASELINE_RUN
    plan = experiment["plan"]
    identity = [experiment["experiment_id"], digest(plan), plan.get("simulation_version", VERSION)]
    return "sim-" + digest(identity)[:16]


def build_run(experiment, assignments, seed, *, as_of=None, preview=False):
    plan = experiment["plan"]
    version, policy = simulation_policy(plan)
    start = datetime.fromisoformat(plan["eligible_as_of"])
    coverage = as_of if as_of is not None else datetime.fromisoformat(plan["refund_maturity_end_exclusive"])
    if coverage.utcoffset() is None or coverage < start:
        raise ValueError("Outcome cutoff requires a time zone and must be at or after the registered lab start.")
    source = load_inputs(experiment, policy=policy)
    source_hash = digest([plan, source[0], sorted(source[1]), *source[2:]])
    identity = [version, policy, source_hash, seed]
    if as_of is not None:
        identity.append(coverage.astimezone(timezone.utc).isoformat())
    builder_plan = "simulation_seed" in plan
    if builder_plan and not preview:
        if seed != plan["simulation_seed"] or as_of is not None:
            raise ValueError("Use the frozen seed and cutoff to save this test, or choose --preview to explore.")
        run_id = registered_run_id(experiment)
    else:
        if builder_plan:
            identity.append(experiment["experiment_id"])
        run_id = "sim-" + digest(identity)[:16]
    traces, events = simulate(experiment, assignments, source, seed, policy=policy)
    if as_of is not None:
        events = [row for row in events if datetime.fromisoformat(row["occurred_at"]) < coverage]
    check_results(plan, assignments, traces, events)
    return run_id, source_hash, coverage, traces, events


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--experiment-id", default=EXPERIMENT_ID)
    parser.add_argument("--as-of", metavar="ISO_TIMESTAMP",
                        help="Save or preview only events before this lab timestamp, including a time zone.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true", help="Run a sensitivity check without saving.")
    mode.add_argument("--verify", action="store_true", help="Recompute and compare the saved run without writing.")
    args = parser.parse_args()
    url = database_url()
    with connect(url) as db:
        experiment = read_experiment(db, args.experiment_id)
        if experiment is None:
            parser.exit(1, "Register the experiment before running the simulator.\n")
        assignments = verify(db, experiment)
    plan = experiment["plan"]
    version, policy = simulation_policy(plan)
    seed = args.seed if args.seed is not None else plan.get("simulation_seed", SEED)
    try:
        as_of = datetime.fromisoformat(args.as_of) if args.as_of is not None else None
        run_id, source_hash, coverage, traces, events = build_run(experiment, assignments, seed, as_of=as_of,
                                                                 preview=args.preview)
    except ValueError as error:
        parser.error(str(error))
    if not args.preview:
        if not args.verify:
            persist(url, run_id, seed, source_hash, traces, events, outcomes_through_exclusive=coverage,
                    experiment_id=args.experiment_id, policy_version=version, policy=policy)
        verify_saved(url, run_id, traces, events)
    print(f"{run_id} | {version} | seed {seed} | {'preview only' if args.preview else 'verified in PostgreSQL'}")
    if coverage < datetime.fromisoformat(plan["refund_maturity_end_exclusive"]):
        print(f"Outcomes pending maturity. Saved activity before {coverage.isoformat()} is provisional.")
    else:
        summarize(plan, traces, events)


if __name__ == "__main__":
    main()
