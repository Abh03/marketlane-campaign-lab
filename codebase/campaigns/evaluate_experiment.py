"""Evaluate the saved Phase 5 run using the registered Phase 4 rules."""

import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime
from fractions import Fraction
from math import hypot, sqrt
from pathlib import Path

from psycopg.types.json import Jsonb
from scipy.stats import fisher_exact, norm

from draft_store import connect, database_url, lock_writes
from discount_test import compare_discount
from register_experiment import AllocationMismatch, digest, read_experiment, verify
from simulate_experiment import BASELINE_RUN, check_results, read_saved_results


VERSION = "retained-purchase-evaluation-v1"
TEST_ARMS = ("A", "B", "CONTROL")


class EvaluationUnavailable(ValueError):
    def __init__(self, status, reason, **details):
        self.result = {"evaluation_status": status, "reason": reason, **details}
        super().__init__(reason)


def checked_run(db, experiment, run_id):
    plan = experiment["plan"]
    experiment_id = experiment["experiment_id"]
    maturity = plan["refund_maturity_end_exclusive"]
    context = {"run_id": run_id, "maturity_exclusive": maturity, "experiment_id": experiment_id}
    if not db.execute("SELECT to_regclass('ml_simulation_runs') IS NOT NULL AS ready").fetchone()["ready"]:
        raise EvaluationUnavailable("PENDING_RUN", "The experiment is registered. Its simulation is still pending.", **context)
    run = db.execute("""
        SELECT r.mode, r.results_sha256, r.seed, r.policy_version, r.policy,
               to_jsonb(r)->>'outcomes_through_exclusive' AS outcomes_through_exclusive
        FROM ml_simulation_runs r WHERE r.run_id = %s AND r.experiment_id = %s
    """, (run_id, experiment_id)).fetchone()
    if not run or run["mode"] != "SIMULATED":
        raise EvaluationUnavailable("PENDING_RUN", "No saved simulation is available for this run.", **context)
    if "simulation_seed" in plan and (run["seed"] != plan["simulation_seed"]
            or run["policy_version"] != plan["simulation_version"] or digest(run["policy"]) != plan["simulation_policy_sha256"]):
        raise EvaluationUnavailable("BLOCKED_INTEGRITY", "The simulation seed or policy differs from the registered plan.",
                                    **context)
    try:
        assignments = verify(db, experiment)
        traces, events = read_saved_results(db, run_id)
        check_results(plan, assignments, traces, events)
    except AllocationMismatch as error:
        raise EvaluationUnavailable(
            "BLOCKED_ALLOCATION", "Sample ratio or assignment mismatch. Decision blocked.",
            allocation_source=error.source, expected_counts=error.expected, observed_counts=error.observed,
            missing_customers=error.missing, unexpected_rows=error.unexpected, changed_arms=error.changed, **context,
        ) from error
    except ValueError as error:
        raise EvaluationUnavailable("BLOCKED_INTEGRITY", str(error), **context) from error
    if digest([traces, events]) != run["results_sha256"]:
        raise EvaluationUnavailable(
            "BLOCKED_INTEGRITY", "The saved events or customer traces do not match the simulation run.", **context,
        )
    coverage = run["outcomes_through_exclusive"]
    if not coverage or datetime.fromisoformat(coverage) < datetime.fromisoformat(maturity):
        raise EvaluationUnavailable(
            "PENDING_MATURITY", "Results pending. Saved outcomes do not yet cover the registered refund window.",
            outcomes_through_exclusive=coverage, **context,
        )
    return run, assignments, events


def aggregate(plan, assignments, events, *, customer_contribution=None):
    maturity = datetime.fromisoformat(plan["refund_maturity_end_exclusive"])
    arms = {row["customer_id"]: row["arm"] for row in assignments if row["arm"] in TEST_ARMS}
    members = Counter(arms.values())
    totals = {arm: Counter() for arm in TEST_ARMS}
    purchases = {}
    refunds = defaultdict(int)
    opt_outs = set()
    contribution = customer_contribution if customer_contribution is not None else Counter()

    for event in events:
        kind = event["event_type"]
        arm = arms[event["customer_id"]]
        if datetime.fromisoformat(event["occurred_at"]) >= maturity:
            if kind == "REFUNDED":
                totals[arm]["late_refunds"] += 1
            continue
        amounts = event["details"]
        if kind == "PURCHASED":
            receipts = amounts["gross_paise"] - amounts["discount_paise"]
            purchases[event["event_id"]] = (event["customer_id"], receipts)
            contribution[event["customer_id"]] += receipts - amounts["cogs_paise"] - amounts["fulfilment_paise"]
        elif kind == "REFUNDED":
            purchase_id = event["purchase_event_id"]
            refunds[purchase_id] += amounts["refund_paise"]
            if refunds[purchase_id] > purchases[purchase_id][1]:
                raise ValueError("Refunds exceed the purchase receipts.")
            totals[arm]["refunds"] += 1
            contribution[event["customer_id"]] += (
                amounts["recovered_cogs_paise"] - amounts["refund_paise"] - amounts["return_handling_paise"]
            )
        elif kind == "EMAIL_ATTEMPTED":
            contribution[event["customer_id"]] -= amounts["cost_paise"]
        elif kind == "OPTED_OUT":
            opt_outs.add(event["customer_id"])

    buyers = {customer for customer, _ in purchases.values()}
    retained = {customer for purchase_id, (customer, receipts) in purchases.items()
                if receipts > refunds.get(purchase_id, 0)}
    bought_by_arm = Counter(arms[customer] for customer in buyers)
    retained_by_arm = Counter(arms[customer] for customer in retained)
    opt_outs_by_arm = Counter(arms[customer] for customer in opt_outs)
    for customer, paise in contribution.items():
        totals[arms[customer]]["contribution_paise"] += paise
    return {
        arm: {
            "assigned": members[arm], "buyers": bought_by_arm[arm], "retained_buyers": retained_by_arm[arm],
            "retained_rate": retained_by_arm[arm] / members[arm],
            "refund_events_at_maturity": totals[arm]["refunds"], "late_refund_events": totals[arm]["late_refunds"],
            "contribution_paise": totals[arm]["contribution_paise"],
            "contribution_per_assigned_inr": totals[arm]["contribution_paise"] / (100 * members[arm]),
            "opt_out_customers": opt_outs_by_arm[arm],
            "opt_out_rate": opt_outs_by_arm[arm] / members[arm],
        }
        for arm in TEST_ARMS
    }


def wilson_interval(successes, n, z):
    p = successes / n
    z2 = z * z
    center = p + z2 / (2 * n)
    radius = z * sqrt(p * (1 - p) / n + z2 / (4 * n * n))
    scale = 1 + z2 / n
    return (center - radius) / scale, (center + radius) / scale


def compare(treatment, control, analysis, guardrails):
    n_t, n_c = treatment["assigned"], control["assigned"]
    t, c = treatment["retained_buyers"], control["retained_buyers"]
    p_t, p_c = Fraction(t, n_t), Fraction(c, n_c)
    lift = p_t - p_c
    margin_difference = (Fraction(treatment["contribution_paise"], 100 * n_t)
                         - Fraction(control["contribution_paise"], 100 * n_c))
    opt_out_rate = Fraction(treatment["opt_out_customers"], n_t)
    alpha = analysis["alpha_per_comparison"]
    p_value = float(fisher_exact([[t, n_t - t], [c, n_c - c]], alternative="two-sided").pvalue)
    z = float(norm.isf(alpha / 2))
    low_t, high_t = wilson_interval(t, n_t, z)
    low_c, high_c = wilson_interval(c, n_c, z)
    lower = float(lift) - hypot(p_t - low_t, high_c - p_c)
    upper = float(lift) + hypot(high_t - p_t, p_c - low_c)
    checks = {
        "minimum_lift": lift * 100 >= Fraction(str(analysis["minimum_lift_percentage_points"])),
        "statistical_evidence": p_value <= alpha,
        "contribution": margin_difference >= Fraction(str(
            guardrails["minimum_contribution_difference_per_assigned_customer_inr"]
        )),
        "opt_outs": opt_out_rate <= Fraction(str(guardrails["maximum_opt_out_share_of_assigned_treatment"])),
    }
    if not checks["contribution"] or not checks["opt_outs"]:
        decision = "PAUSE_GUARDRAIL"
    elif all(checks.values()):
        decision = "QUALIFIES_FOR_APPROVAL"
    else:
        decision = "INCONCLUSIVE"
    return {
        "retained_lift_percentage_points": float(lift * 100),
        "p_value": p_value,
        "newcombe_interval_percentage_points": [100 * lower, 100 * upper],
        "confidence_level": 1 - alpha,
        "contribution_difference_per_assigned_inr": float(margin_difference),
        "checks": checks,
        "failed_checks": [name for name, passed in checks.items() if not passed],
        "decision": decision,
    }


def evaluate_outcomes(plan, assignments, events):
    contribution = Counter()
    metrics = aggregate(plan, assignments, events, customer_contribution=contribution)
    comparisons = {arm: compare(metrics[arm], metrics["CONTROL"], plan["analysis"], plan["guardrails"])
                   for arm in ("A", "B")}
    candidates = [arm for arm, result in comparisons.items() if result["decision"] == "QUALIFIES_FOR_APPROVAL"]
    discount = {}
    if rules := plan.get("discount_test"):
        comparison = compare_discount(rules, metrics, assignments, contribution)
        candidates = [] if comparison["failed_checks"] else [rules["offer_arm"]]
        discount = {"discount_comparison": comparison}
    return {"arm_metrics": metrics, "comparisons_vs_control": comparisons, "qualifying_variants": candidates,
            "rollout_reserve": plan["counts"]["ROLLOUT"],
            "rollout_status": "PENDING_HUMAN_APPROVAL" if candidates else "HOLD", **discount}


def evaluate(db, run_id):
    owner = None
    if db.execute("SELECT to_regclass('ml_simulation_runs') IS NOT NULL AS ready").fetchone()["ready"]:
        owner = db.execute("SELECT experiment_id FROM ml_simulation_runs WHERE run_id = %s", (run_id,)).fetchone()
    if not owner:
        raise EvaluationUnavailable("PENDING_RUN", "No saved simulation is available for this run.", run_id=run_id)
    experiment = read_experiment(db, owner["experiment_id"])
    run, assignments, events = checked_run(db, experiment, run_id)
    plan = experiment["plan"]
    return {
        "experiment_id": experiment["experiment_id"], "run_id": run_id, "mode": run["mode"],
        "evaluator_version": VERSION, "simulation_results_sha256": run["results_sha256"],
        "plan_sha256": digest(plan), "maturity_exclusive": plan["refund_maturity_end_exclusive"],
        "registered_rules": {
            "analysis": plan["analysis"], "guardrails": plan["guardrails"],
            **({"discount_test": plan["discount_test"]} if plan.get("discount_test") else {}),
        },
        **evaluate_outcomes(plan, assignments, events),
    }


def save_or_verify_evaluation(db, run_id, *, verify_only=False):
    if not verify_only:
        lock_writes(db)
    report = evaluate(db, run_id)
    if not verify_only:
        db.execute(Path(__file__).with_name("evaluation_schema.sql").read_text(encoding="utf-8"))
    if not db.execute("SELECT to_regclass('ml_experiment_evaluations') IS NOT NULL AS ready").fetchone()["ready"]:
        raise ValueError("No saved evaluation to verify.")
    saved = db.execute("""
        SELECT report FROM ml_experiment_evaluations WHERE run_id = %s AND evaluator_version = %s
    """, (run_id, VERSION)).fetchone()
    if saved:
        if saved["report"] != report:
            raise ValueError("Recomputed evaluation differs from the saved decision.")
    else:
        if verify_only:
            raise ValueError("No saved evaluation to verify.")
        db.execute("""
            INSERT INTO ml_experiment_evaluations (run_id, evaluator_version, report)
            VALUES (%s, %s, %s)
        """, (run_id, VERSION, Jsonb(report)))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", default=BASELINE_RUN)
    parser.add_argument("--verify", action="store_true", help="Compare with the saved evaluation without writing.")
    args = parser.parse_args()
    with connect(database_url()) as db:
        if args.verify:
            db.read_only = True
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        try:
            report = save_or_verify_evaluation(db, args.run_id, verify_only=args.verify)
        except EvaluationUnavailable as error:
            print(json.dumps(error.result, indent=2))
            raise SystemExit(2)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
