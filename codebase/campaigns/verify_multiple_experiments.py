"""Verify two saved experiments and optionally add the labelled Group 3 simulation example."""

import argparse
import secrets
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from fastapi.testclient import TestClient

from campaign_builder import campaign_action, draft_snapshot, save_campaign
from campaign_experiments import register_campaign_experiment, run_campaign_experiment
from dashboard import create_app, initialize_workspace
from draft_store import connect, database_url, lock_writes
from evaluate_experiment import save_or_verify_evaluation
from historical_rates import HISTORICAL_VERSION
from register_experiment import digest, read_experiment, verify
from rollout import status
from simulate_experiment import (
    BASELINE_RUN, POLICY, SEED, VERSION, build_run, persist, read_saved_results, registered_run_id, simulation_policy,
)
from staff import ROLES, create_account
from verify_campaign_builder import HEADERS, ORIGIN, PASSWORD, action, create, login
from verify_evaluation_gates import seed_registration
from verify_marketing_questions import classroom_state
from verify_scenario_fixtures import fixture_database


EXAMPLE = {
    "name": "Reconnect with less-recent buyers (simulated example)",
    "objective": "Compare a restock reminder with browsing inspiration for customers who buy less often but still browse.",
    "group_id": "group_3", "offer_id": "", "budget": "",
    "subject_A": "Restock your everyday favorites", "body_A": "Revisit the essentials you like to keep on hand.",
    "subject_B": "Browse ideas for a fresh routine", "body_B": "Explore the store for something that fits your next order.",
}
DESIGN = {"revision": 1, "per_arm": 354, "control_pct": 4, "lift_pct": 5, "seed": 73}
EXAMPLE_ID = UUID("6a7ae4d5-ad5a-4b29-94a8-05652a24f688")


def schedule(clients, content):
    _, analyst, manager, approver = clients
    path = create(analyst, content)
    assert action(manager, path, "REQUEST_REVIEW").status_code == 303
    assert action(approver, path, "APPROVE").status_code == 303
    assert action(manager, path, "SCHEDULE").status_code == 303
    return path


def plan_from(location):
    return parse_qs(urlsplit(location).query)["experiment_id"][0]


def check_saved(url, experiment_id, *, disjoint_from=None):
    with connect(url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        experiment = read_experiment(db, experiment_id)
        rows = verify(db, experiment)
        run_id = registered_run_id(experiment)
        report = save_or_verify_evaluation(db, run_id, verify_only=True)
        traces, events = read_saved_results(db, run_id)
        counts = db.execute("""
            SELECT arm, count(*) AS customers, count(DISTINCT e.customer_id) FILTER (WHERE e.event_type = 'EMAIL_ATTEMPTED') AS attempts
            FROM ml_experiment_assignments x LEFT JOIN ml_simulation_events e ON e.customer_id = x.customer_id
              AND e.run_id = %s AND e.event_type = 'EMAIL_ATTEMPTED'
            WHERE experiment_id = %s GROUP BY arm
        """, (run_id, experiment_id)).fetchall()
    assert {row["arm"]: row["customers"] for row in counts} == experiment["plan"]["counts"], counts
    assert all(row["attempts"] == 0 for row in counts if row["arm"] in ("CONTROL", "ROLLOUT")), counts
    if disjoint_from is not None:
        assert not {row["customer_id"] for row in rows} & disjoint_from
    primary = experiment["plan"]["counts"]
    assert sum(primary[arm] for arm in ("A", "B", "CONTROL")) == len(traces)
    assert report["experiment_id"] == experiment_id
    return experiment, report, traces, events


def check_workspace(url, app, guest, baseline_report, baseline_ids):
    with connect(url) as db:
        for role in ROLES:
            create_account(db, role.lower(), role, PASSWORD)
    clients = [login(app, role) for role in ROLES]
    viewer, analyst, manager, approver = clients
    try:
        overlapping = schedule(clients, {**EXAMPLE, "name": "Overlapping repeat-buyer test", "group_id": "group_2"})
        conflict = manager.post(f"{overlapping}/experiment",
                                data={**DESIGN, "per_arm": 250, "control_pct": 10, "seed": 74})
        assert conflict.status_code == 409 and "during its protected window" in conflict.text
        with connect(url) as db:
            assert not db.execute("SELECT 1 FROM ml_campaign_experiments").fetchone()
        print("Dashboard rejected the same-window repeat-buyer audience before saving any new assignments.")
        path = create(analyst, EXAMPLE)
        register_url = f"{path}/experiment"
        assert manager.post(register_url, data=DESIGN).status_code == 409
        assert action(manager, path, "REQUEST_REVIEW").status_code == 303
        assert action(approver, path, "APPROVE").status_code == 303
        assert action(manager, path, "SCHEDULE").status_code == 303
        assert "Register experiment" in manager.get(path).text
        assert viewer.post(register_url, data={**DESIGN, "role": "MANAGER"}).status_code == 403
        assert analyst.post(register_url, data=DESIGN).status_code == 403
        assert manager.post(register_url, data={**DESIGN, "per_arm": 394}).status_code == 422
        location = manager.post(register_url, data=DESIGN)
        assert location.status_code == 303, location.text
        results_url = location.headers["location"]
        experiment_id = plan_from(results_url)
        assert manager.post(register_url, data=DESIGN).headers["location"] == results_url
        assert manager.post(register_url, data={**DESIGN, "seed": 74}).status_code == 409
        queued = manager.get(results_url)
        assert "Results pending" in queued.text and "fewer customers than the planning target" in queued.text
        assert "Simulator starting rates" in queued.text and "195 / 3600" in queued.text and "5.42%" in queued.text
        assert "354" in queued.text and "118" in queued.text and "group" in queued.text
        assert guest.get(results_url).status_code == 403
        run = f"/campaigns/experiments/{experiment_id}/simulate"
        assert viewer.post(run).status_code == 403
        assert "Run saved simulation" not in viewer.get(results_url).text
        assert analyst.post(run, headers={"Origin": "https://other.invalid"}).status_code == 403
        with connect(url) as db:
            experiment = read_experiment(db, experiment_id)
            assignments = verify(db, experiment)
        early_id, inputs, coverage, traces, events = build_run(
            experiment, assignments, SEED, as_of=datetime.fromisoformat("2026-01-09T10:00:00+05:30"), preview=True,
        )
        version, policy = simulation_policy(experiment["plan"])
        assert version == HISTORICAL_VERSION and policy["historical_calibration"]["mode"] == "OFFLINE_SYNTHETIC"
        persist(url, early_id, SEED, inputs, traces, events, outcomes_through_exclusive=coverage,
                experiment_id=experiment_id, policy_version=version, policy=policy)
        pending = viewer.get(f"{results_url}&run_id={early_id}")
        assert "do not yet cover the registered refund window" in pending.text
        assert "Simulated outcomes" not in pending.text
        response = analyst.post(run)
        assert response.status_code == 303, response.text
        experiment, report, traces, events = check_saved(url, experiment_id, disjoint_from=baseline_ids)
        counts = experiment["plan"]["counts"]
        assert counts == {"A": 354, "B": 354, "CONTROL": 354, "ROLLOUT": 118}
        assert experiment["plan"]["audience"]["segment_id"] == "group_3"
        again = manager.post(run)
        assert again.status_code == 303, again.text
        assert check_saved(url, experiment_id)[1:] == (report, traces, events)
        with connect(url) as db:
            assert db.execute("SELECT count(*) AS n FROM ml_experiments").fetchone()["n"] == 2
            assert db.execute("SELECT count(*) AS n FROM ml_simulation_runs WHERE experiment_id = %s",
                              (experiment_id,)).fetchone()["n"] == 2  # one early fixture plus one official run
            assert save_or_verify_evaluation(db, BASELINE_RUN, verify_only=True) == baseline_report
        result = viewer.get(results_url)
        assert "Simulated outcomes" in result.text and report["run_id"] in result.text
        assert "Original repeat-buyer test" in result.text and "Reconnect with less-recent buyers" in result.text
        assert "Simulated outcomes" not in viewer.get(f"{results_url}&run_id={BASELINE_RUN}").text
        assert "Simulated outcomes" not in viewer.get(f"/experiment?run_id={report['run_id']}").text
        assert viewer.get("/experiment").status_code == 200
        print("Two campaigns: their approved copy, plans, assignments, runs and results stayed separate. Early results and mismatched run IDs were blocked. Retry kept one official run.")

        offered = schedule(clients, {**EXAMPLE, "name": "Offer experiment fixture", "group_id": "group_1",
                                     "offer_id": "OF01-D10", "budget": "200"})
        offer_location = manager.post(f"{offered}/experiment", data=DESIGN)
        assert offer_location.status_code == 303, offer_location.text
        offer_id = plan_from(offer_location.headers["location"])
        offer_run = analyst.post(f"/campaigns/experiments/{offer_id}/simulate")
        assert offer_run.status_code == 303, offer_run.text
        offer_test, _, _, offer_events = check_saved(url, offer_id)
        purchases = [row for row in offer_events if row["event_type"] == "PURCHASED" and row["details"].get("offer_id")]
        assert purchases and all(row["details"]["origin"] == "modeled_email_effect" for row in purchases)
        assert sum(row["details"]["discount_paise"] + row["details"]["shipping_subsidy_paise"] for row in purchases) <= 20000
        assert len(purchases) <= offer_test["plan"]["test_offer"]["stock_example"]["available_pieces"]
        print("Offer fixture: frozen catalog terms applied to eligible simulated redemptions within subsidy and stock, with no discounts on control purchases.")
    finally:
        for client in clients:
            client.close()


def save_example(url):
    """Create an explicitly labelled internal simulation with credentials that are never issued."""
    initialize_workspace(url, Path(__file__).with_name("no-legacy-import-for-example.sqlite3"))
    manager = {"username": "example-lab-manager", "role": "MANAGER"}
    approver = {"username": "example-lab-approver", "role": "APPROVER"}
    content, _ = draft_snapshot(EXAMPLE)
    with connect(url) as db:
        lock_writes(db)
        for staff in (manager, approver):
            existing = db.execute("SELECT role FROM ml_staff WHERE username = %s", (staff["username"],)).fetchone()
            if existing and existing["role"] != staff["role"]:
                raise ValueError("An example account already exists with a different role.")
            if not existing:
                create_account(db, staff["username"], staff["role"], secrets.token_urlsafe(48))
        row = db.execute("""
            SELECT x.experiment_id, v.content FROM ml_campaign_versions v
            JOIN ml_campaigns c USING (campaign_id) JOIN ml_campaign_experiments x USING (campaign_id, revision)
            WHERE c.created_by = %s AND v.content->>'name' = %s
        """, (manager["username"], EXAMPLE["name"])).fetchone()
        if row:
            if row["content"] != content:
                raise ValueError("The saved example differs from the documented fixture.")
            experiment_id = row["experiment_id"]
        else:
            campaign_id, revision = save_campaign(db, manager, content, new_id=EXAMPLE_ID)
            campaign_action(db, manager, campaign_id, revision, "REQUEST_REVIEW")
            campaign_action(db, approver, campaign_id, revision, "APPROVE")
            campaign_action(db, manager, campaign_id, revision, "SCHEDULE")
            example_policy = {"simulation_version": VERSION, "simulation_policy_sha256": digest(POLICY)}
            experiment_id = register_campaign_experiment(db, manager, campaign_id, revision, DESIGN,
                                                         policy_to_replay=example_policy)
    return run_campaign_experiment(url, manager, experiment_id)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save-example", action="store_true", help="Keep the labelled simulated example in the project database.")
    args = parser.parse_args()
    url = database_url()
    with connect(url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        original = read_experiment(db)
        assignments = verify(db, original)
        traces, events = read_saved_results(db, BASELINE_RUN)
        baseline = save_or_verify_evaluation(db, BASELINE_RUN, verify_only=True)
        classroom = classroom_state(db)
        rollout = status(db)
    assert rollout["status"] == "HOLD" and classroom["classmate_sends"] == 0
    baseline_ids = {row["customer_id"] for row in assignments}
    with fixture_database(url) as fixture:
        seed_registration(fixture, original, assignments)
        maturity = datetime.fromisoformat(original["plan"]["refund_maturity_end_exclusive"])
        persist(fixture, BASELINE_RUN, SEED, "isolated-original-replay", traces, events, outcomes_through_exclusive=maturity)
        with connect(fixture) as db:
            assert save_or_verify_evaluation(db, BASELINE_RUN) == baseline
        app = create_app(fixture, legacy=Path(__file__).with_name("no-fixture-legacy.sqlite3"),
                         classroom_scopes={"classmates": fixture, "rehearsal": fixture})
        with TestClient(app, base_url=ORIGIN, headers=HEADERS, follow_redirects=False) as guest:
            check_workspace(fixture, app, guest, baseline, baseline_ids)
    if args.save_example:
        report = save_example(url)
        experiment, _, _, _ = check_saved(url, report["experiment_id"], disjoint_from=baseline_ids)
        print(f"Saved Group 3 example: {report['experiment_id']} / {report['run_id']} / {experiment['plan']['counts']}")
        print(f"Retained buyers A / B / control: {[report['arm_metrics'][arm]['retained_buyers'] for arm in ('A', 'B', 'CONTROL')]}")
        print(f"Planning {experiment['plan']['analysis']['sample_size']} / rollout {report['rollout_status']}")
    with connect(url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        assert save_or_verify_evaluation(db, BASELINE_RUN, verify_only=True) == baseline
        assert status(db) == rollout and classroom_state(db) == classroom
    print("Original experiment replayed unchanged. All 83 remain on HOLD. Classmate and personal rehearsal records were untouched.")


if __name__ == "__main__":
    main()
