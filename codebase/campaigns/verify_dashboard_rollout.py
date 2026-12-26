"""Verify the dashboard rollout and optionally save a labelled walkthrough."""

import argparse
import secrets
import shutil
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from campaign_builder import campaign_action, draft_snapshot, eligible_count, save_campaign
from campaign_experiments import campaign_experiment, register_campaign_experiment
from dashboard import create_app, initialize_workspace
from draft_store import connect, database_url, lock_writes
from evaluate_experiment import save_or_verify_evaluation
from inspect_beauty_audience import SOURCE
from register_experiment import EXPERIMENT_ID, digest, read_experiment, verify
from rollout import EMAIL_COST, approve_rollout, dispatch, has_approvals_table, status
from rollout_routes import DEMO_ID
from simulate_experiment import build_run, check_results, persist, registered_run_id, simulation_policy
from staff import ROLES, audit, create_account
from verify_campaign_builder import HEADERS, ORIGIN, PASSWORD, login
from verify_historical_simulator import GROUP3, saved_state
from verify_scenario_fixtures import fixture_database


DEMO_NAME = "Rollout walkthrough (simulated demo fixture)"
DEMO_FORM = {
    "name": DEMO_NAME, "objective": "Show what happens after a simulated treatment qualifies for human review.",
    "group_id": "group_1", "offer_id": "", "budget": "",
    "subject_A": "Restock the essentials you use regularly", "body_A": "Revisit your favorites for the week ahead.",
    "subject_B": "Discover ideas for your next order", "body_B": "Browse the store for something that suits your routine.",
}
LAB_CLOCK = "2026-01-19T10:00"
DEMO_MANAGER = {"username": "rollout-demo-manager", "role": "MANAGER"}
DEMO_APPROVER = {"username": "rollout-demo-approver", "role": "APPROVER"}


def walkthrough_events(experiment, assignments, traces):
    """Build deliberately qualifying test outcomes. These are fixture events."""
    plan = experiment["plan"]
    start = datetime.fromisoformat(plan["eligible_as_of"]).astimezone(timezone.utc)
    test_ids = [row["customer_id"] for row in traces if row["inputs"]["can_send"]]
    rows = [dict(event_id=f"walkthrough-attempt-{customer}", customer_id=customer, event_type="EMAIL_ATTEMPTED",
                 occurred_at=start.isoformat(), purchase_event_id=None, details={"cost_paise": EMAIL_COST}) for customer in test_ids]
    bought_at = (start + timedelta(days=1)).isoformat()
    for arm, number in (("A", 155), ("B", 57), ("CONTROL", 52)):
        customers = [row["customer_id"] for row in assignments if row["arm"] == arm][:number]
        for customer in customers:
            rows.append(dict(event_id=f"walkthrough-purchase-{customer}", customer_id=customer, event_type="PURCHASED",
                             occurred_at=bought_at, purchase_event_id=None, details={"origin": "organic",
                             "gross_paise": 130_000, "discount_paise": 0, "cogs_paise": 75_000, "fulfilment_paise": 8_000}))
    return sorted(rows, key=lambda row: (row["occurred_at"], row["event_id"]))


def seed_walkthrough(url):
    content, audience = draft_snapshot(DEMO_FORM)
    design = {"per_arm": (eligible_count(audience) - 10) // 3, "control_pct": 10, "lift_pct": 5, "seed": 73}
    with connect(url) as db:
        lock_writes(db)
        for staff in (DEMO_MANAGER, DEMO_APPROVER):
            account = db.execute("SELECT role FROM ml_staff WHERE username = %s", (staff["username"],)).fetchone()
            if account and account["role"] != staff["role"]:
                raise ValueError("A walkthrough account already exists with a different role.")
            if not account:
                create_account(db, staff["username"], staff["role"], secrets.token_urlsafe(48))
        linked = campaign_experiment(db, DEMO_ID, 1)
        if linked:
            experiment_id = linked["experiment_id"]
        else:
            campaign_id, revision = save_campaign(db, DEMO_MANAGER, content, new_id=DEMO_ID)
            campaign_action(db, DEMO_MANAGER, campaign_id, revision, "REQUEST_REVIEW")
            campaign_action(db, DEMO_APPROVER, campaign_id, revision, "APPROVE")
            campaign_action(db, DEMO_MANAGER, campaign_id, revision, "SCHEDULE")
            experiment_id = register_campaign_experiment(db, DEMO_MANAGER, campaign_id, revision, design)
        experiment = read_experiment(db, experiment_id)
        assignments = verify(db, experiment)
    assert experiment["plan"]["name"] == DEMO_NAME
    seed = experiment["plan"]["simulation_seed"]
    version, policy = simulation_policy(experiment["plan"])
    run_id, _, maturity, traces, _ = build_run(experiment, assignments, seed)
    assert run_id == registered_run_id(experiment)
    events = walkthrough_events(experiment, assignments, traces)
    check_results(experiment["plan"], assignments, traces, events)
    persist(url, run_id, seed, digest(["rollout-walkthrough-fixture-v1", experiment["plan"]]), traces, events,
            outcomes_through_exclusive=maturity, experiment_id=experiment_id, policy_version=version, policy=policy)
    with connect(url) as db:
        report = save_or_verify_evaluation(db, run_id)
    assert report["qualifying_variants"] == ["A"] and report["rollout_reserve"] == 10, report
    return experiment_id, run_id, maturity


def queue_state(url, experiment_id):
    with connect(url) as db:
        rows = db.execute("""
            SELECT j.*, r.mode, r.outcome, r.attempted_at FROM ml_rollout_jobs j
            LEFT JOIN ml_rollout_receipts r USING (request_key) WHERE experiment_id = %s ORDER BY j.customer_id
        """, (experiment_id,)).fetchall()
    return Counter(row["state"] for row in rows), rows


def queue_form(count=1, operation="process", at=LAB_CLOCK):
    return {"operation": operation, "count": count, "at": at}


def make_app(url, directory):
    def forbidden_mailer():
        raise AssertionError("The simulated dashboard tried to use a real mail provider.")

    return create_app(url, legacy=Path(directory) / "absent.sqlite3",
                      classroom_scopes={"classmates": url, "rehearsal": url}, classroom_mailer=forbidden_mailer)


def check_dashboard(url, directory, official):
    app = make_app(url, directory)
    with TestClient(app, base_url=ORIGIN, headers=HEADERS, follow_redirects=False) as guest:
        with connect(url) as db:
            for role in ROLES:
                create_account(db, role.lower(), role, PASSWORD)
        experiment_id, run_id, _ = seed_walkthrough(url)
        path = f"/campaigns/rollout/{experiment_id}"
        approve, process = f"{path}/approve", f"{path}/queue"
        approval = {"variant": "A", "budget": "0.24", "at": LAB_CLOCK}
        with login(app, "APPROVER") as approver, login(app, "MANAGER") as manager, login(app, "VIEWER") as viewer:
            assert guest.get(path).status_code == 403
            reader = viewer.get(path)
            assert "Awaiting rollout approval" in reader.text and "Demo fixture" in reader.text
            assert "Approve simulated rollout" not in reader.text and "Process simulated queue" not in reader.text
            assert "Open simulated rollout workspace" in viewer.get(f"/experiment?experiment_id={experiment_id}").text
            assert manager.post(process, data=queue_form()).status_code == 409
            assert manager.post(approve, data=approval).status_code == 403
            assert viewer.post(approve, data={**approval, "role": "APPROVER"}).status_code == 403
            assert approver.post(approve, data={**approval, "variant": "B"}).status_code == 409
            early = approver.post(approve, data={**approval, "at": "2026-01-18T10:00"})
            assert early.status_code == 409 and "maturity cutoff" in early.text
            assert approver.post(approve, data=approval, headers={"Origin": "https://other.invalid"}).status_code == 403
            accepted = approver.post(approve, data=approval)
            assert accepted.status_code == 303, accepted.text
            assert approver.post(approve, data=approval).status_code == 303
            assert approver.post(approve, data={**approval, "budget": "0.32"}).status_code == 409
            assert approver.post(process, data=queue_form()).status_code == 403
            assert queue_state(url, experiment_id)[0] == {"QUEUED": 10}
            with connect(url) as db:
                report = save_or_verify_evaluation(db, run_id, verify_only=True)
                db.execute("UPDATE ml_experiment_evaluations SET report = %s WHERE run_id = %s",
                           (Jsonb(dict(report, rollout_status="HOLD")), run_id))
            changed_report = manager.post(process, data=queue_form())
            assert changed_report.status_code == 409 and "evaluation changed" in changed_report.text
            assert queue_state(url, experiment_id)[0] == {"QUEUED": 10}
            with connect(url) as db:
                db.execute("UPDATE ml_experiment_evaluations SET report = %s WHERE run_id = %s", (Jsonb(report), run_id))
            checkpoint = manager.post(process, data=queue_form(count=2, operation="reserve"))
            assert checkpoint.status_code == 303, checkpoint.text
            counts, rows = queue_state(url, experiment_id)
            assert counts == {"QUEUED": 8, "RESERVED": 2}
            first, second = rows[:2]
            assert first["attempted_at"] is None and second["attempted_at"] is None
    copied_source = Path(directory) / "rollout-consent-copy.db"
    shutil.copyfile(SOURCE, copied_source)
    with closing(sqlite3.connect(copied_source)) as db, db:
        update = db.execute("""
            UPDATE channel_consents SET status = 'OPTED_OUT', effective_at = '2026-01-19 10:01:00'
            WHERE channel = 'EMAIL' AND customer_id = ?
        """, (first["customer_id"],))
        assert update.rowcount == 1
    reopened = make_app(url, directory)
    with TestClient(reopened, base_url=ORIGIN, headers=HEADERS), login(reopened, "MANAGER") as manager:
        with patch("rollout_routes.SOURCE", copied_source), patch("rollout.delivery_outcome", return_value="BOUNCED"):
            response = manager.post(process, data=queue_form(count=2, at="2026-01-19T10:01"))
        assert response.status_code == 303, response.text
        counts, rows = queue_state(url, experiment_id)
        assert counts == {"QUEUED": 8, "BLOCKED": 1, "SIMULATED": 1}
        assert rows[0]["reason"] == "EMAIL_CONSENT_REQUIRED" and rows[0]["attempted_at"] is None
        assert (rows[1]["request_key"], rows[1]["reserved_at"]) == (second["request_key"], second["reserved_at"])
        assert rows[1]["outcome"] == "BOUNCED" and rows[1]["mode"] == "SIMULATED"
        with patch("rollout_routes.SOURCE", copied_source), patch("rollout.delivery_outcome", return_value="DELIVERED"):
            response = manager.post(process, data=queue_form(count=20, at="2026-01-19T10:01"))
        assert response.status_code == 303, response.text
        assert manager.post(process, data=queue_form(count=20, at="2026-01-19T10:01")).status_code == 303
        counts, rows = queue_state(url, experiment_id)
        assert counts == {"BLOCKED": 7, "SIMULATED": 3}
        assert sum(row["cost_paise"] for row in rows) == 24
        assert Counter(row["reason"] for row in rows if row["state"] == "BLOCKED") == {
            "EMAIL_CONSENT_REQUIRED": 1, "APPROVED_BUDGET_EXHAUSTED": 6,
        }
        page = manager.get(f"{path}?state=SIMULATED")
        assert "Simulated delivery" in page.text and "Simulated bounce" in page.text and second["request_key"] in page.text
        blocked = manager.get(f"{path}?state=BLOCKED")
        assert "Email consent is missing or was withdrawn" in blocked.text and "Approved rollout budget exhausted" in blocked.text
        with connect(url) as db:
            assert not db.execute("""
                SELECT j.customer_id FROM ml_rollout_jobs j JOIN ml_experiment_assignments a USING (experiment_id, customer_id)
                WHERE j.experiment_id = %s AND a.arm <> 'ROLLOUT'
            """, (experiment_id,)).fetchall()
            assert status(db, experiment_id)["approval"]["run_id"] == run_id
            assert status(db, experiment_id)["approval"]["approved_by"] == "approver"
            assert db.execute("""
                SELECT count(*) AS count FROM ml_staff_audit WHERE outcome='DENIED' AND action='APPROVE_SIMULATED_ROLLOUT'
            """).fetchone()["count"] == 2
            assert not db.execute("SELECT 1 FROM ml_classroom_deliveries").fetchall()
    assert all(run[3]["rollout_status"] == "HOLD" for run in official.values())
    print("Dashboard: held gates, role checks and the frozen evaluation passed. Approval queued ten reserve customers. A fresh app resumed two checkpoints.")
    print("Receipts: three simulated attempts, including a controlled bounce. One changed opt-in and six out-of-budget jobs were blocked. Retry added no receipts.")


def save_walkthrough(url):
    initialize_workspace(url, Path(__file__).with_name("no-legacy-import-for-rollout.sqlite3"))
    experiment_id, run_id, maturity = seed_walkthrough(url)
    with connect(url) as db:
        current = status(db, experiment_id)
        if current["status"] != "APPROVED":
            approve_rollout(db, experiment_id, run_id, "A", EMAIL_COST * 4, maturity,
                            approved_by=DEMO_APPROVER["username"])
            audit(db, DEMO_APPROVER, "APPROVE_SIMULATED_ROLLOUT", "ALLOWED", campaign_id=DEMO_ID, revision=1)
    counts, _ = queue_state(url, experiment_id)
    if counts == {"QUEUED": 10}:
        dispatch(url, maturity, limit=4, experiment_id=experiment_id, checkpoint_only=True)
        dispatch(url, maturity, limit=3, experiment_id=experiment_id)
        dispatch(url, maturity, limit=1, experiment_id=experiment_id, checkpoint_only=True)
        with connect(url) as db:
            for action in ("RESERVE_SIMULATED_ROLLOUT", "PROCESS_SIMULATED_ROLLOUT", "RESERVE_SIMULATED_ROLLOUT"):
                audit(db, DEMO_MANAGER, action, "ALLOWED", campaign_id=DEMO_ID, revision=1)
    counts, rows = queue_state(url, experiment_id)
    print(f"Saved walkthrough: /campaigns/rollout/{experiment_id} / {run_id}")
    print(f"Queue: {dict(counts)}. Outcomes: {dict(Counter(row['outcome'] for row in rows if row['outcome']))}.")


def check_dashboard_quiet_hours(url, directory):
    source = Path(directory) / "rollout-quiet-copy.db"
    shutil.copyfile(SOURCE, source)
    app = make_app(url, directory)
    with TestClient(app, base_url=ORIGIN, headers=HEADERS):
        with connect(url) as db:
            for role in ("MANAGER", "APPROVER"):
                create_account(db, role.lower(), role, PASSWORD)
        experiment_id, _, _ = seed_walkthrough(url)
        path = f"/campaigns/rollout/{experiment_id}"
        with login(app, "APPROVER") as approver, login(app, "MANAGER") as manager:
            assert approver.post(f"{path}/approve", data={
                "variant": "A", "budget": "0.08", "at": LAB_CLOCK,
            }).status_code == 303
            first = queue_state(url, experiment_id)[1][0]
            with closing(sqlite3.connect(source)) as db, db:
                db.execute("UPDATE customer_preferences SET quiet_start_hour = 21, quiet_end_hour = 8 "
                           "WHERE customer_id = ?", (first["customer_id"],))
            with patch("rollout_routes.SOURCE", source):
                assert manager.post(f"{path}/queue", data=queue_form(at="2026-01-19T23:00")).status_code == 303
                page = manager.get(path)
                assert "Quiet hours · due 20 Jan 2026 08:00" in page.text
                pending = queue_state(url, experiment_id)[1][0]
                assert pending["state"] == "QUEUED" and pending["cost_paise"] == 0
                assert manager.post(f"{path}/queue", data=queue_form(at="2026-01-20T08:00")).status_code == 303
                result = queue_state(url, experiment_id)[1][0]
                assert result["request_key"] == pending["request_key"]
                assert result["state"] == "SIMULATED" and result["scheduled_for"] is None
    print("Dashboard displayed the quiet-hours reason and next 08:00 lab time, then processed the same saved job.")


def held_state(url):
    official, _, original_rollout, classroom = saved_state(url)
    with connect(url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        second_rollout = status(db, GROUP3)
        assert original_rollout["status"] == second_rollout["status"] == "HOLD"
        if has_approvals_table(db):
            assert not db.execute("SELECT 1 FROM ml_rollout_jobs WHERE experiment_id = ANY(%s)",
                                  ([EXPERIMENT_ID, GROUP3],)).fetchall()
    assert [item[3]["rollout_reserve"] for item in official.values()] == [83, 118]
    assert all(item[3]["rollout_status"] == "HOLD" for item in official.values())
    assert classroom["classmates"] == classroom["approvals"] == classroom["classmate_sends"] == 0
    return official, original_rollout, second_rollout, classroom


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save-demo", action="store_true", help="Keep a separate simulated walkthrough in the project database.")
    args = parser.parse_args()
    url = database_url()
    before = held_state(url)
    with TemporaryDirectory(prefix="marketlane-rollout-dashboard-") as directory:
        with fixture_database(url) as fixture:
            check_dashboard(fixture, directory, before[0])
        with fixture_database(url) as fixture:
            check_dashboard_quiet_hours(fixture, directory)
    if args.save_demo:
        save_walkthrough(url)
    assert held_state(url) == before
    print("The original 83 and second 118 remain on hold. Their saved results and all classroom records matched exactly.")


if __name__ == "__main__":
    main()
