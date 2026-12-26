"""Recount historical email rates and compare lift assumptions without saving runs."""

import csv
import json
import shutil
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from campaign_experiments import sample_size
from draft_store import connect, database_url
from evaluate_experiment import evaluate_outcomes, save_or_verify_evaluation
from historical_rates import EMAIL_LIFT_ASSUMPTIONS, HISTORY_MODE, RATE_LABELS, historical_policy, measure_email_history
from inspect_beauty_audience import SOURCE, segment_profile_path
from register_experiment import EXPERIMENT_ID, digest, read_experiment, verify
from rollout import status
from simulate_experiment import POLICY, SEED, build_run, check_results, load_inputs, read_saved_results, registered_run_id, simulate
from verify_marketing_questions import classroom_state


GROUP3 = "campaign-6a7ae4d5ad5a4b2994a805652a24f688-r1"
CUTOFF = "2026-01-01 00:00:00"
EXPECTED = {"bounce": (195, 3600), "open": (1197, 3405), "click_given_open": (263, 1197),
            "opt_out": (27, 3405), "refund": (22, 192)}


def independent_rates(cutoff):
    stop = datetime.fromisoformat(cutoff)
    with closing(sqlite3.connect(SOURCE.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        email = {variant for variant, in db.execute("SELECT variant_id FROM message_variants WHERE channel='EMAIL'")}
        attempts = {key: (datetime.fromisoformat(sent), state) for key, variant, sent, state in db.execute("""
            SELECT delivery_id, variant_id, sent_at, provider_status FROM campaign_deliveries
            WHERE mode = ? AND sent_at < ?
        """, (HISTORY_MODE, cutoff)) if variant in email}
        events = defaultdict(lambda: defaultdict(list))
        for key, event, date in db.execute("SELECT delivery_id, event_type, event_time FROM response_events"):
            if key in attempts:
                events[key][event].append(datetime.fromisoformat(date))
        orders = db.execute("""
            SELECT marketing_order_id, delivery_id, placed_at, refund_inr FROM marketing_orders
            WHERE mode = ? AND observation_complete = 1
        """, (HISTORY_MODE,)).fetchall()
    seven, fourteen = timedelta(days=7), timedelta(days=14)
    delivered = {key: sent for key, (sent, state) in attempts.items() if state == "DELIVERED" and sent + seven <= stop}
    opened, clicked, unsubscribed = set(), set(), set()
    for key, sent in delivered.items():
        response_end = min(sent + seven, stop)
        opens = [time for time in events[key]["OPENED"] if sent <= time < response_end]
        if opens:
            opened.add(key)
            if any(min(opens) <= time < response_end for time in events[key]["CLICKED"]):
                clicked.add(key)
        if any(sent <= time < response_end for time in events[key]["UNSUBSCRIBED"]):
            unsubscribed.add(key)
    mature, refunded = set(), set()
    for order, key, date, refund in orders:
        if key not in attempts:
            continue
        sent = attempts[key][0]
        purchase = datetime.fromisoformat(date)
        if sent <= purchase < sent + seven and purchase + fourteen <= stop:
            mature.add(order)
            if refund > 0 and any(purchase <= time < purchase + fourteen for time in events[key]["REFUNDED"]):
                refunded.add(order)
    return {"bounce": (sum(state == "BOUNCED" for _, state in attempts.values()), len(attempts)),
            "open": (len(opened), len(delivered)), "click_given_open": (len(clicked), len(opened)),
            "opt_out": (len(unsubscribed), len(delivered)), "refund": (len(refunded), len(mature))}


def counts(history):
    return {name: (row["numerator"], row["denominator"]) for name, row in history["rates"].items()}


def check_history():
    history = measure_email_history(CUTOFF)
    assert counts(history) == independent_rates(CUTOFF) == EXPECTED
    assert history["partial_refunds"] == 1 and history["refunds_without_event_in_window"] == 0
    earlier = "2025-12-01 00:00:00"
    assert counts(measure_email_history(earlier)) == independent_rates(earlier)
    assert measure_email_history(earlier)["campaigns"] == 1
    with TemporaryDirectory(prefix="marketlane-rate-check-") as directory:
        copy = Path(directory) / SOURCE.name
        shutil.copyfile(SOURCE, copy)
        with closing(sqlite3.connect(copy)) as db, db:
            db.execute("""
                INSERT INTO response_events
                SELECT event_id || '-fixture-copy', delivery_id, customer_id, event_type, event_time,
                       source, idempotency_key || '-fixture-copy' FROM response_events WHERE event_type = 'OPENED'
            """)
            changed = db.execute("""
                INSERT INTO response_events
                SELECT 'rate-late-open-fixture', d.delivery_id, d.customer_id, 'OPENED', ?,
                       'RATE_FIXTURE', 'rate-late-open-fixture' FROM campaign_deliveries d
                WHERE d.provider_status = 'DELIVERED' AND NOT EXISTS (
                    SELECT 1 FROM response_events e WHERE e.delivery_id = d.delivery_id AND e.event_type = 'OPENED'
                ) ORDER BY d.delivery_id LIMIT 1
            """, (CUTOFF,))
            assert changed.rowcount == 1
        assert measure_email_history(CUTOFF, source=copy) == history
    for name, rate in history["rates"].items():
        print(f"{RATE_LABELS[name]}: {rate['numerator']} / {rate['denominator']} = {rate['rate']:.2%}")
    print("Independent counts matched. Duplicate opens and an event at the cutoff did not change the rates.")
    return history


def saved_state(url):
    results = {}
    with connect(url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        for key in (EXPERIMENT_ID, GROUP3):
            experiment = read_experiment(db, key)
            assignments = verify(db, experiment)
            run_id = registered_run_id(experiment)
            run = db.execute("SELECT * FROM ml_simulation_runs WHERE run_id = %s", (run_id,)).fetchone()
            report = save_or_verify_evaluation(db, run_id, verify_only=True)
            traces, events = read_saved_results(db, run_id)
            results[key] = (experiment, assignments, run, report, traces, events)
        row_counts = db.execute("""
            SELECT (SELECT count(*) FROM ml_experiments) AS plans,
                   (SELECT count(*) FROM ml_simulation_runs) AS runs,
                   (SELECT count(*) FROM ml_experiment_evaluations) AS evaluations
        """).fetchone()
        return results, row_counts, status(db), classroom_state(db)


def retained_counts(plan, assignments, events):
    cutoff = datetime.fromisoformat(plan["refund_maturity_end_exclusive"])
    mature = [row for row in events if datetime.fromisoformat(row["occurred_at"]) < cutoff]
    refunds = Counter()
    for row in mature:
        if row["event_type"] == "REFUNDED":
            refunds[row["purchase_event_id"]] += row["details"]["refund_paise"]
    buyers = {row["customer_id"] for row in mature if row["event_type"] == "PURCHASED"
              and row["details"]["gross_paise"] - row["details"]["discount_paise"] > refunds[row["event_id"]]}
    return Counter(row["arm"] for row in assignments if row["customer_id"] in buyers)


def check_assumptions(history, results):
    for key, (experiment, assignments, run, report, old_traces, old_events) in results.items():
        assert report["rollout_status"] == "HOLD"
        seed = run["seed"]
        assert seed == SEED
        replay_id, input_hash, _, traces, events = build_run(experiment, assignments, seed)
        assert replay_id == run["run_id"] and input_hash == run["input_sha256"] and (traces, events) == (old_traces, old_events)
        print(f"Read-only sensitivity for {key} ({len(assignments)} assigned including reserve)")
        baseline_control = None
        baseline_delivery = None
        retained = None
        for lift in EMAIL_LIFT_ASSUMPTIONS:
            policy = historical_policy(POLICY, history, incremental_purchase=lift)
            source = load_inputs(experiment, policy=policy)
            traces, events = simulate(experiment, assignments, source, seed, policy=policy)
            plan = experiment["plan"]
            check_results(plan, assignments, traces, events)
            assert simulate(experiment, list(reversed(assignments)), source, seed, policy=policy) == (traces, events)
            control = {row["customer_id"] for row in assignments if row["arm"] == "CONTROL"}
            control_events = [row for row in events if row["customer_id"] in control]
            delivery_events = [row for row in events if row["event_type"] not in {"PURCHASED", "REFUNDED"}]
            if baseline_control is None:
                baseline_control, baseline_delivery = control_events, delivery_events
            assert control_events == baseline_control and delivery_events == baseline_delivery
            result = evaluate_outcomes(plan, assignments, events)
            metrics = [result["arm_metrics"][arm]["retained_buyers"] for arm in ("A", "B", "CONTROL")]
            counted = retained_counts(plan, assignments, events)
            assert metrics == [counted[arm] for arm in ("A", "B", "CONTROL")]
            if retained is not None:
                assert all(new >= old for new, old in zip(metrics, retained, strict=True))
            retained = metrics
            print(json.dumps({"base_email_lift_pct": 100 * lift, "retained_A_B_control": metrics,
                              "variant_checks": {arm: row["failed_checks"] for arm, row in result["comparisons_vs_control"].items()},
                              "would_qualify": result["qualifying_variants"], "hypothetical_status": result["rollout_status"],
                              "trace_fingerprint": digest([traces, events])[:14]}))


def compare_planning_choices(history, results):
    with segment_profile_path().open(encoding="utf-8-sig", newline="") as file:
        profiles = {row["customer_id"]: row for row in csv.DictReader(file)}
    eligible = {row["customer_id"] for item in results.values() for row in item[1]}
    inactive = {customer for customer in eligible if int(profiles[customer]["delivered_orders"]) > 0
                and float(profiles[customer]["days_since_last_delivered_order"]) >= 90}
    print("Planning comparison among the two already screened audiences. The simple rule selects past buyers inactive for at least 90 days.")
    for key, (experiment, assignments, _, _, _, _) in results.items():
        plan = experiment["plan"]
        rule = plan["analysis"]
        power = sample_size(plan["counts"]["A"], rule["planned_control_rate"], rule["minimum_lift_percentage_points"] / 100)
        members = {row["customer_id"] for row in assignments}
        decisions = {}
        for lift in EMAIL_LIFT_ASSUMPTIONS:
            policy = historical_policy(POLICY, history, incremental_purchase=lift)
            source = load_inputs(experiment, policy=policy)
            outcomes = Counter()
            for seed in range(SEED - 2, SEED + 3):
                traces, events = simulate(experiment, assignments, source, seed, policy=policy)
                check_results(plan, assignments, traces, events)
                report = evaluate_outcomes(plan, assignments, events)
                outcomes["QUALIFIED" if report["qualifying_variants"] else "HOLD"] += 1
            decisions[f"{100 * lift:g}%"] = dict(outcomes)
        print(json.dumps({"experiment": key, "assigned_per_arm": plan["counts"]["A"], "power": power,
                          "audience_size": len(members), "selected_by_90_day_rule": len(members & inactive),
                          "decisions_across_five_seeds": decisions}))


def main():
    history = check_history()
    url = database_url()
    before = saved_state(url)
    assert before[2]["status"] == "HOLD" and before[3]["classmate_sends"] == 0
    assert [item[3]["rollout_reserve"] for item in before[0].values()] == [83, 118]
    check_assumptions(history, before[0])
    compare_planning_choices(history, before[0])
    assert saved_state(url) == before
    print("Both official policies, assignments, runs, outcomes and HOLD decisions replayed exactly. No preview was saved.")


if __name__ == "__main__":
    main()
