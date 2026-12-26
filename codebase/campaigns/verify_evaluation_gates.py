"""Acceptance checks for refund maturity and frozen allocation in a disposable schema."""

import json
import os
import subprocess
import sys
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from dashboard import create_app
from draft_store import connect, database_url
from evaluate_experiment import EvaluationUnavailable, save_or_verify_evaluation
from marketing_questions import read_evaluation, read_postgres
from register_experiment import EXPERIMENT_ID, read_experiment, verify
from simulate_experiment import BASELINE_RUN, SEED, persist, read_saved_results
from verify_marketing_questions import classroom_state
from verify_scenario_fixtures import fixture_database


CAMPAIGNS = Path(__file__).resolve().parent


def command(url, script, *args, expected_exit=0):
    result = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", str(CAMPAIGNS / script), *args],
        env={**os.environ, "MARKETLANE_DATABASE_URL": url}, capture_output=True, text=True, encoding="utf-8", timeout=90,
    )
    assert result.returncode == expected_exit, (script, result.returncode, result.stdout, result.stderr)
    return result.stdout


def seed_registration(url, experiment, assignments):
    with connect(url) as db:
        db.execute((CAMPAIGNS / "experiment_schema.sql").read_text(encoding="utf-8"))
        db.execute("INSERT INTO ml_experiments (experiment_id, plan, draft_snapshot) VALUES (%s, %s, %s)",
                   (EXPERIMENT_ID, Jsonb(experiment["plan"]), Jsonb(experiment["draft_snapshot"])))
        with db.cursor() as cursor:
            cursor.executemany("""
                INSERT INTO ml_experiment_assignments (experiment_id, customer_id, arm, category, subject, body)
                VALUES (%(experiment_id)s, %(customer_id)s, %(arm)s, %(category)s, %(subject)s, %(body)s)
            """, [{**row, "experiment_id": EXPERIMENT_ID} for row in assignments])


def blocked(url, run_id, status):
    with connect(url) as db:
        try:
            save_or_verify_evaluation(db, run_id)
        except EvaluationUnavailable as error:
            outcome = error.result
        else:
            raise AssertionError(f"{run_id} reached the decision writer.")
    assert outcome["evaluation_status"] == status and "comparisons_vs_control" not in outcome, outcome
    return outcome


def decision_count(url):
    with read_postgres(url) as db:
        if not db.execute("SELECT to_regclass('ml_experiment_evaluations') IS NOT NULL AS ready").fetchone()["ready"]:
            return 0
        return db.execute("SELECT count(*) AS n FROM ml_experiment_evaluations").fetchone()["n"]


def check_maturity(url, plan, assignments, traces, client):
    start = datetime.fromisoformat(plan["eligible_as_of"])
    maturity = datetime.fromisoformat(plan["refund_maturity_end_exclusive"])
    for day in (3, 7, 13):
        coverage = (start + timedelta(days=day)).isoformat()
        saved = command(url, "simulate_experiment.py", "--as-of", coverage)
        run_id = saved.split()[0]
        assert "Outcomes pending maturity" in saved and "retained" not in saved
        pending = json.loads(command(url, "evaluate_experiment.py", "--run-id", run_id, expected_exit=2))
        assert pending["evaluation_status"] == "PENDING_MATURITY" and "rollout_status" not in pending
        assert datetime.fromisoformat(pending["outcomes_through_exclusive"]) == datetime.fromisoformat(coverage)
        assert decision_count(url) == 0
    pending_page = client.get("/experiment", params={"run_id": run_id}).text
    assert "Results pending" in pending_page and "Simulated outcomes" not in pending_page

    customer = next(row["customer_id"] for row in assignments if row["arm"] == "A")
    purchase = {
        "event_id": "test-day-3-purchase", "customer_id": customer, "event_type": "PURCHASED",
        "occurred_at": (start + timedelta(days=3)).astimezone(timezone.utc).isoformat(),
        "purchase_event_id": None,
        "details": {"gross_paise": 10000, "discount_paise": 0, "cogs_paise": 4000, "fulfilment_paise": 1200},
    }
    refund = {
        "event_id": "test-day-10-refund", "customer_id": customer, "event_type": "REFUNDED",
        "occurred_at": (start + timedelta(days=10)).astimezone(timezone.utc).isoformat(),
        "purchase_event_id": purchase["event_id"],
        "details": {"refund_paise": 10000, "recovered_cogs_paise": 3200, "return_handling_paise": 1800},
    }
    persist(url, "test-day-4", SEED, "fixture", traces, [purchase],
            outcomes_through_exclusive=start + timedelta(days=4))
    blocked(url, "test-day-4", "PENDING_MATURITY")
    persist(url, "test-one-second-early", SEED, "fixture", traces, [purchase, refund],
            outcomes_through_exclusive=maturity - timedelta(seconds=1))
    blocked(url, "test-one-second-early", "PENDING_MATURITY")
    assert decision_count(url) == 0
    persist(url, "test-at-maturity", SEED, "fixture", traces, [purchase, refund],
            outcomes_through_exclusive=maturity)
    with connect(url) as db:
        report = save_or_verify_evaluation(db, "test-at-maturity")
    assert decision_count(url) == 1
    assert report["arm_metrics"]["A"]["retained_buyers"] == 0
    assert report["arm_metrics"]["A"]["refund_events_at_maturity"] == 1
    assert report["arm_metrics"]["A"]["contribution_paise"] == -3800
    print("SC12: days 3, 7 and 13 and one second before maturity stayed pending. Day-10 refund was counted at maturity.")


def check_allocation(url, maturity, traces, client):
    shifted = deepcopy(traces)
    group_a = [row for row in shifted if row["inputs"]["arm"] == "A"]
    for row in group_a[:20]:
        row["inputs"]["arm"] = "B"
    persist(url, "test-ratio", SEED, "fixture", shifted, [], outcomes_through_exclusive=maturity)
    previous = decision_count(url)
    issue = blocked(url, "test-ratio", "BLOCKED_ALLOCATION")
    assert issue["expected_counts"] == {"A": 250, "B": 250, "CONTROL": 250}
    assert issue["observed_counts"] == {"A": 230, "B": 270, "CONTROL": 250} and issue["changed_arms"] == 20
    page = client.get("/experiment", params={"run_id": "test-ratio"}).text
    assert "Evaluation blocked" in page and "<td>250</td><td>230</td>" in page and "Simulated outcomes" not in page

    swapped = deepcopy(traces)
    a = next(row for row in swapped if row["inputs"]["arm"] == "A")
    b = next(row for row in swapped if row["inputs"]["arm"] == "B")
    a["inputs"]["arm"], b["inputs"]["arm"] = "B", "A"
    persist(url, "test-swap", SEED, "fixture", swapped, [], outcomes_through_exclusive=maturity)
    issue = blocked(url, "test-swap", "BLOCKED_ALLOCATION")
    assert issue["expected_counts"] == issue["observed_counts"] and issue["changed_arms"] == 2
    assert decision_count(url) == previous
    print("SC22: 230/270/250 versus planned 250/250/250 was blocked. An equal-count arm swap was blocked too.")


def main():
    url = database_url()
    with read_postgres(url) as db:
        before = classroom_state(db)
        experiment = read_experiment(db)
        assignments = verify(db, experiment)
        traces, events = read_saved_results(db, BASELINE_RUN)
        baseline = read_evaluation(db)["report"]
    assert baseline["rollout_status"] == "HOLD" and baseline["rollout_reserve"] == 83
    assert [baseline["arm_metrics"][arm]["retained_buyers"] for arm in ("A", "B", "CONTROL")] == [28, 35, 19]
    maturity = datetime.fromisoformat(experiment["plan"]["refund_maturity_end_exclusive"])

    with fixture_database(url) as fixture_url:
        seed_registration(fixture_url, experiment, assignments)
        app = create_app()
        app.state.database_url = fixture_url
        client = TestClient(app, base_url="http://localhost")
        check_maturity(fixture_url, experiment["plan"], assignments, traces, client)
        check_allocation(fixture_url, maturity, traces, client)
        persist(fixture_url, BASELINE_RUN, SEED, "fixture", traces, events, outcomes_through_exclusive=maturity)
        with connect(fixture_url) as db:
            saved = save_or_verify_evaluation(db, BASELINE_RUN)
        assert saved == baseline
        assert "Rollout on hold" in client.get("/experiment").text
        assert "All 83 reserve customers are on hold" in client.get("/questions?topic=scale").text
        with connect(fixture_url) as db:
            db.execute("UPDATE ml_simulation_runs SET outcomes_through_exclusive=NULL WHERE run_id=%s", (BASELINE_RUN,))
        assert "Saved outcomes do not yet cover" in client.get("/questions?topic=scale").text
        assert "Simulated outcomes" not in client.get("/experiment").text
        persist(fixture_url, BASELINE_RUN, SEED, "fixture", traces, events, outcomes_through_exclusive=maturity)
        with connect(fixture_url) as db:
            db.execute("""
                UPDATE ml_experiment_assignments SET arm='B'
                WHERE experiment_id=%s AND customer_id=(SELECT min(customer_id) FROM ml_experiment_assignments
                                                         WHERE experiment_id=%s AND arm='A')
            """, (EXPERIMENT_ID, EXPERIMENT_ID))
        issue = blocked(fixture_url, BASELINE_RUN, "BLOCKED_ALLOCATION")
        assert issue["expected_counts"]["A"] == 250 and issue["observed_counts"]["A"] == 249
        assert issue["observed_counts"]["B"] == 251
        for path in ("/experiment", "/questions?topic=scale", "/questions?topic=funnel"):
            body = client.get(path).text
            assert "Decision blocked" in body and "0.0299" not in body
        print("Dashboard: unknown coverage and changed assignments hid a previously saved decision.")
    with read_postgres(url) as db:
        assert classroom_state(db) == before
        assert read_evaluation(db)["report"] == baseline
    print("Baseline replay matched exactly. All 83 reserve customers remain on HOLD. No classroom records changed.")


if __name__ == "__main__":
    main()
