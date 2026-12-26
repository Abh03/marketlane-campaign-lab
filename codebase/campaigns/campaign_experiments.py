"""Register a scheduled campaign revision and run its frozen simulation plan."""

from datetime import datetime, timedelta
from math import ceil, sqrt
from pathlib import Path
from statistics import NormalDist
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from campaign_builder import CampaignConflict, campaign_state, lock_campaign
from campaign_overlap import registration_conflict
from discount_test import RULES as DISCOUNT_RULES, planned_sample_size
from draft_store import connect, lock_writes
from evaluate_experiment import save_or_verify_evaluation
from historical_rates import HISTORICAL_VERSION, historical_policy, measure_email_history
from inspect_beauty_audience import SOURCE
from marketing_questions import table_exists
from register_experiment import EXPERIMENT_ID, assign_arms, digest, read_experiment, verify
from rollout import source_snapshot
from simulate_experiment import POLICY, SEED, build_run, persist, registered_run_id, simulation_policy, verify_saved
from staff import WRITERS, audit


ALPHA = 0.025
POWER_TARGET = 0.80


def initialize_experiment_workspace(db):
    for script in ("experiment_schema.sql", "campaign_experiments.sql"):
        db.execute(Path(__file__).with_name(script).read_text(encoding="utf-8"))


def campaign_experiment(db, campaign_id, revision):
    if not table_exists(db, "ml_campaign_experiments"):
        return None
    return db.execute("SELECT experiment_id FROM ml_campaign_experiments WHERE campaign_id = %s AND revision = %s",
                      (campaign_id, revision)).fetchone()


def staff_experiments(db):
    if not table_exists(db, "ml_campaign_experiments"):
        return []
    return db.execute("""
        SELECT l.experiment_id, l.campaign_id, l.revision, x.plan
        FROM ml_campaign_experiments l JOIN ml_experiments x USING (experiment_id)
        ORDER BY x.registered_at DESC, l.experiment_id
    """).fetchall()


def sample_size(per_arm, baseline, lift):
    """Normal approximation for an equal-sized two-proportion comparison."""
    target = baseline + lift
    midpoint = (baseline + target) / 2
    null_sd = sqrt(2 * midpoint * (1 - midpoint))
    alternative_sd = sqrt(baseline * (1 - baseline) + target * (1 - target))
    normal = NormalDist()
    z_alpha = normal.inv_cdf(1 - ALPHA / 2)
    z_power = normal.inv_cdf(POWER_TARGET)
    required = ceil(((z_alpha * null_sd + z_power * alternative_sd) / lift) ** 2)
    critical = z_alpha * null_sd
    scaled = lift * sqrt(per_arm)
    power = normal.cdf((scaled - critical) / alternative_sd) + normal.cdf((-scaled - critical) / alternative_sd)
    return {"recommended_per_arm": required, "approximate_power": round(power, 4),
            "target_power": POWER_TARGET, "method": "Normal approximation for planning one comparison"}


def suggested_plan(audience):
    eligible = [row["customer_id"] for row in audience["members"] if not row["reasons"]]
    with source_snapshot(SOURCE) as lab:
        lab.execute("CREATE TEMP TABLE audience_members (customer_id TEXT PRIMARY KEY)")
        lab.executemany("INSERT INTO audience_members VALUES (?)", [(customer,) for customer in eligible])
        counts = lab.execute("""
            WITH bounds AS (SELECT value AS cutoff FROM metadata WHERE key = 'feature_cutoff_exclusive')
            SELECT count(DISTINCT o.customer_id) AS buyers
            FROM orders o JOIN audience_members USING (customer_id) CROSS JOIN bounds
            WHERE o.placed_at >= datetime(bounds.cutoff, '-28 days') AND o.placed_at < bounds.cutoff
              AND o.status_updated_at < bounds.cutoff AND o.order_status = 'DELIVERED'
            GROUP BY CAST((julianday(o.placed_at) - julianday(bounds.cutoff, '-28 days')) / 7 AS INTEGER)
        """).fetchall()
    buyers = sum(row["buyers"] for row in counts)
    control_pct = min(90, max(0.1, round(100 * buyers / (4 * len(eligible)), 1)))
    per_arm = min((len(eligible) - 1) // 3, max(2, len(eligible) * 3 // 10))
    return {"per_arm": per_arm, "control_pct": control_pct, "lift_pct": 5, "seed": 73,
            "buyers": buyers, "weekly_slots": 4 * len(eligible),
            "target": sample_size(per_arm, control_pct / 100, 0.05)["recommended_per_arm"]}


def freeze_plan(campaign, form, *, previous_plan=None):
    content = campaign["content"]
    review = campaign["actions"]["REQUEST_REVIEW"]["detail"]
    approved = campaign["actions"]["APPROVE"]["detail"]
    audience = review["audience"]
    schedule = campaign["actions"]["SCHEDULE"]["detail"]
    if (digest(content) != approved["content_sha256"] or digest(audience) != approved["audience_sha256"]
            or audience["starts_at"] != schedule["starts_at"] or audience["timezone"] != schedule["timezone"]
            or content["group_id"] != audience["group_id"] or content["segment_run_id"] != audience["segment_run_id"]):
        raise CampaignConflict("The approval, audience and schedule must match the same campaign version.")
    try:
        per_arm = int(form.get("per_arm", ""))
        baseline = float(form.get("control_pct", "")) / 100
        lift_pct = float(form.get("lift_pct", ""))
        seed = int(form.get("seed", ""))
    except (ValueError, TypeError):
        raise ValueError("Enter the test size, control rate, minimum lift and assignment seed.") from None
    if not (0 < baseline < 1 and 0.1 <= lift_pct < 100 and baseline + lift_pct / 100 < 1):
        raise ValueError("Enter a positive control rate and lift that add up to less than 100%.")
    if not 0 <= seed < 2**32:
        raise ValueError("Pick an assignment seed between zero and 4,294,967,295.")
    eligible = [row["customer_id"] for row in audience["members"] if not row["reasons"]]
    reserve = len(eligible) - 3 * per_arm
    if per_arm < 2 or reserve < 1:
        raise ValueError("Keep at least two customers in each of A, B and control, and at least one in reserve.")
    counts = dict(A=per_arm, B=per_arm, CONTROL=per_arm, ROLLOUT=reserve)
    arms = assign_arms(eligible, counts, seed)
    variants = {arm: {"subject": copy["subject"], "body": copy["body"]}
                for arm, copy in content["variants"].items()}
    assignments = [dict(customer_id=customer, arm=arm, category=None,
                        subject=variants.get(arm, {}).get("subject"), body=variants.get(arm, {}).get("body"))
                   for customer, arm in sorted(arms.items())]
    start = datetime.fromisoformat(schedule["starts_at"]).replace(tzinfo=ZoneInfo(schedule["timezone"]))
    with source_snapshot(SOURCE) as lab:
        cutoff = lab.execute("SELECT value FROM metadata WHERE key = 'feature_cutoff_exclusive'").fetchone()[0]
    campaign_id, revision = str(campaign["campaign_id"]), campaign["revision"]
    target = {"segment_id": audience["group_id"], "segment_run_id": audience["segment_run_id"], "channel": "EMAIL"}
    draft = {"campaign_id": campaign_id, "campaign_revision": revision, "name": content["name"],
             "objective": content["objective"], "mode": "SIMULATED", "audience": target, "offer_id": content["offer_id"],
             "variants": variants}
    offer = content.get("offer")
    if content.get("discount_test"):
        draft["discount_test"] = True
    plan = {
        "status": "REGISTERED", "campaign_id": campaign_id, "campaign_revision": revision,
        "name": content["name"], "mode": "SIMULATED", "objective": content["objective"], "audience": target,
        "feature_cutoff_exclusive": cutoff, "lab_timezone": schedule["timezone"], "eligible_as_of": start.isoformat(),
        "source_group_size": len(audience["members"]), "excluded_count": len(audience["members"]) - len(eligible),
        "audience_sha256": approved["audience_sha256"], "eligibility_rule_version": audience["rule_version"],
        "draft_source": {"campaign_id": campaign_id, "revision": revision, "approved_sha256": approved["content_sha256"]},
        "draft_sha256": digest(draft), "counts": counts, "seed": seed, "simulation_seed": SEED,
        "offer_id": content["offer_id"], "test_offer": dict(offer, budget_paise=content["budget_paise"]) if offer else None,
        "assignments_sha256": digest(assignments),
        "assignment_method": "Sort customer IDs, shuffle with the recorded seed, then allocate A, B, CONTROL and ROLLOUT.",
        "purchase_window_end_exclusive": (start + timedelta(days=7)).isoformat(),
        "refund_maturity_end_exclusive": (start + timedelta(days=14)).isoformat(),
        "primary_metric": "Share of assigned customers with at least one purchase retained at refund maturity.",
        "analysis": {"planned_control_rate": baseline, "minimum_lift_percentage_points": lift_pct,
                     "method": "Two-sided Fisher exact tests, A vs CONTROL and B vs CONTROL, once at maturity.",
                     "familywise_alpha": 0.05, "alpha_per_comparison": ALPHA,
                     "sample_size": sample_size(per_arm, baseline, lift_pct / 100)},
        "guardrails": {"minimum_contribution_difference_per_assigned_customer_inr": 0,
                       "maximum_opt_out_share_of_assigned_treatment": 0.02},
    }
    if draft.get("discount_test"):
        if not offer or offer["stock_example"]["available_pieces"] < 3 * per_arm:
            raise ValueError("Use a matched item with enough stock to cover all assigned test customers.")
        rules = previous_plan["discount_test"] if previous_plan else {
            **DISCOUNT_RULES, "sku": offer["stock_example"]["sku"],
            "planning_minimum_per_arm": planned_sample_size(DISCOUNT_RULES),
        }
        plan["discount_test"] = rules
        plan["primary_metric"] = "Retained contribution in INR per assigned customer, B versus A, at refund maturity."
    if previous_plan is not None:
        version, frozen_policy = simulation_policy(previous_plan)
        plan.update(simulation_version=version, simulation_policy_sha256=digest(frozen_policy))
        if "simulation_policy" in previous_plan:
            plan["simulation_policy"] = frozen_policy
    else:
        policy = historical_policy(POLICY, measure_email_history(cutoff))
        plan.update(simulation_version=HISTORICAL_VERSION, simulation_policy_sha256=digest(policy), simulation_policy=policy)
    return plan, draft, assignments


def register_campaign_experiment(db, actor, campaign_id, revision, form, *, policy_to_replay=None):
    if actor["role"] != "MANAGER":
        raise PermissionError("Only a manager can register a campaign experiment.")
    lock_writes(db)
    campaign = lock_campaign(db, campaign_id, revision)
    if campaign_state(campaign) != "Scheduled":
        raise CampaignConflict("Schedule an approved campaign revision before registering its experiment.")
    existing = campaign_experiment(db, campaign_id, revision)
    if existing:
        experiment = read_experiment(db, existing["experiment_id"])
        plan, draft, _ = freeze_plan(campaign, form, previous_plan=experiment["plan"])
        if experiment["plan"] != plan or experiment["draft_snapshot"] != draft:
            raise CampaignConflict("This revision already has a frozen experiment plan.")
        verify(db, experiment)
        return existing["experiment_id"]
    plan, draft, assignments = freeze_plan(campaign, form, previous_plan=policy_to_replay)
    experiment_id = f"campaign-{campaign_id.hex}-r{revision}"
    if reason := registration_conflict(db, experiment_id, plan, assignments):
        raise CampaignConflict(reason)
    db.execute("INSERT INTO ml_experiments (experiment_id, plan, draft_snapshot) VALUES (%s, %s, %s)",
               (experiment_id, Jsonb(plan), Jsonb(draft)))
    with db.cursor() as cursor:
        cursor.executemany("""
            INSERT INTO ml_experiment_assignments (experiment_id, customer_id, arm, category, subject, body)
            VALUES (%(experiment_id)s, %(customer_id)s, %(arm)s, %(category)s, %(subject)s, %(body)s)
        """, [dict(row, experiment_id=experiment_id) for row in assignments])
    verify(db, read_experiment(db, experiment_id))
    db.execute("""
        INSERT INTO ml_campaign_experiments (campaign_id, revision, experiment_id, registered_by)
        VALUES (%s, %s, %s, %s)
    """, (campaign_id, revision, experiment_id, actor["username"]))
    audit(db, actor, "REGISTER_EXPERIMENT", "ALLOWED", campaign_id=campaign_id, revision=revision)
    return experiment_id


def run_campaign_experiment(url, actor, experiment_id):
    if actor["role"] not in WRITERS:
        raise PermissionError("Only an analyst or manager can run a campaign simulation.")
    with connect(url) as db:
        linked = db.execute("SELECT * FROM ml_campaign_experiments WHERE experiment_id = %s", (experiment_id,)).fetchone()
        if not linked or experiment_id == EXPERIMENT_ID:
            raise LookupError("Campaign experiment unavailable.")
        experiment = read_experiment(db, experiment_id)
        assignments = verify(db, experiment)
    seed = experiment["plan"]["simulation_seed"]
    version, policy = simulation_policy(experiment["plan"])
    run_id = registered_run_id(experiment)
    with connect(url) as db:
        official_saved = table_exists(db, "ml_simulation_runs") and db.execute("""
            SELECT 1 FROM ml_simulation_runs WHERE run_id = %s AND experiment_id = %s
        """, (run_id, experiment_id)).fetchone()
    if not official_saved:
        run_id, source_hash, coverage, traces, events = build_run(experiment, assignments, seed)
        persist(url, run_id, seed, source_hash, traces, events, outcomes_through_exclusive=coverage,
                experiment_id=experiment_id, policy_version=version, policy=policy)
        verify_saved(url, run_id, traces, events)
    with connect(url) as db:
        report = save_or_verify_evaluation(db, run_id)
        audit(db, actor, "RUN_SIMULATION", "ALLOWED", campaign_id=linked["campaign_id"], revision=linked["revision"])
    return report
