"""Register or run the preregistered matched reminder and discount simulation."""

import argparse
import json
import secrets
from pathlib import Path
from uuid import UUID

from campaign_builder import campaign_action, campaign_version, draft_snapshot, save_campaign
from campaign_experiments import register_campaign_experiment, run_campaign_experiment
from dashboard import initialize_workspace
from draft_store import connect, database_url, lock_writes
from evaluate_experiment import save_or_verify_evaluation
from register_experiment import digest, read_experiment, verify
from rollout import frozen_message, has_approvals_table, status
from simulate_experiment import build_run, check_results, read_saved_results, registered_run_id
from staff import create_account


CAMPAIGN_ID = UUID("f0cc2d48-74dd-44cd-99e2-7476d6962130")
EXPERIMENT_ID = f"campaign-{CAMPAIGN_ID.hex}-r1"
MANAGER = {"username": "discount-test-manager", "role": "MANAGER"}
APPROVER = {"username": "discount-test-approver", "role": "APPROVER"}
FORM = {"name": "Pantry reminder with and without a discount (simulation)", "group_id": "group_3",
        "objective": "Compare retained profit with and without a grocery discount on the same reminder.",
        "offer_id": "OF04-D10", "offer_scope": "discount_test", "budget": "5000",
        "subject_A": "Restock your pantry essentials", "subject_B": "Restock your pantry essentials",
        "body_A": "Take a moment to review your go-to pantry essentials before your next shop.",
        "body_B": "Take a moment to review your go-to pantry essentials before your next shop."}
DESIGN = {"per_arm": 354, "control_pct": 2, "lift_pct": 5, "seed": 73}


def register(url):
    initialize_workspace(url, None, seed_legacy_copy=False)
    content, _ = draft_snapshot(FORM)
    with connect(url) as db:
        lock_writes(db)
        saved = campaign_version(db, CAMPAIGN_ID)
        if saved is None:
            for staff in (MANAGER, APPROVER):
                account = db.execute("SELECT role FROM ml_staff WHERE username = %s", (staff["username"],)).fetchone()
                if account is None:
                    create_account(db, staff["username"], staff["role"], secrets.token_urlsafe(48))
                elif account["role"] != staff["role"]:
                    raise ValueError("The existing demo account has an unexpected role.")
            campaign_id, revision = save_campaign(db, MANAGER, content, new_id=CAMPAIGN_ID)
            campaign_action(db, MANAGER, campaign_id, revision, "REQUEST_REVIEW")
            campaign_action(db, APPROVER, campaign_id, revision, "APPROVE")
            campaign_action(db, MANAGER, campaign_id, revision, "SCHEDULE")
        elif saved["content"] != content or saved["revision"] != 1:
            raise ValueError("The saved discount comparison differs from its declared treatment.")
        experiment_id = register_campaign_experiment(db, MANAGER, CAMPAIGN_ID, 1, DESIGN)
        assert experiment_id == EXPERIMENT_ID
        plan = read_experiment(db, experiment_id)["plan"]
    return plan


def record_results(url, expected_plan_hash):
    with connect(url) as db:
        experiment = read_experiment(db, EXPERIMENT_ID)
        if not experiment or digest(experiment["plan"]) != expected_plan_hash:
            raise ValueError("Register the experiment first and pass its exact saved plan hash.")
        assignments = verify(db, experiment)
    report = run_campaign_experiment(url, MANAGER, EXPERIMENT_ID)
    assert report == run_campaign_experiment(url, MANAGER, EXPERIMENT_ID)
    assert report["plan_sha256"] == expected_plan_hash and report["run_id"] == registered_run_id(experiment)
    with connect(url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        assert save_or_verify_evaluation(db, report["run_id"], verify_only=True) == report
        traces, events = read_saved_results(db, report["run_id"])
        assert db.execute("SELECT count(*) AS total FROM ml_simulation_runs WHERE experiment_id = %s",
                          (EXPERIMENT_ID,)).fetchone()["total"] == 1
        assert status(db, EXPERIMENT_ID)["status"] == "HOLD"
        if has_approvals_table(db):
            assert not db.execute("SELECT 1 FROM ml_rollout_jobs WHERE experiment_id = %s LIMIT 1",
                                  (EXPERIMENT_ID,)).fetchone()
    plan = experiment["plan"]
    _, _, _, replay_traces, replay_events = build_run(experiment, assignments, plan["simulation_seed"])
    assert (traces, events) == (replay_traces, replay_events)
    a, a_offer, _ = frozen_message(experiment, "A")
    b, b_offer, _ = frozen_message(experiment, "B")
    assert a_offer is None and b_offer["terms"]["offer_id"] == FORM["offer_id"]
    assert a["subject"] == b["subject"] and b["body"].startswith(a["body"] + " Simulated offer.")
    arms = {row["customer_id"]: row["arm"] for row in assignments}
    redemptions = [row for row in events if row["event_type"] == "PURCHASED" and row["details"].get("offer_id")]
    assert redemptions and all(arms[row["customer_id"]] == "B" for row in redemptions)
    invalid = {**plan, "test_offer": {**plan["test_offer"], "budget_paise": 1}}
    try:
        check_results(invalid, assignments, traces, events)
    except ValueError as error:
        assert "exceed the frozen stock or subsidy budget" in str(error)
    else:
        raise AssertionError("The offer budget check allowed redemptions over the limit.")
    subsidy = sum(row["details"]["discount_paise"] + row["details"]["shipping_subsidy_paise"] for row in redemptions)
    assert subsidy <= plan["test_offer"]["budget_paise"]
    assert not any(arms[row["customer_id"]] in {"CONTROL", "ROLLOUT"} for row in events
                   if row["event_type"] == "EMAIL_ATTEMPTED")
    return report, {"discount_redemptions": len(redemptions), "subsidy_inr": subsidy / 100,
                    "organic_redemptions": sum(row["details"]["origin"] == "organic" for row in redemptions)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument("--register", action="store_true", help="Save the plan without running it.")
    operation.add_argument("--run", metavar="PLAN_SHA256", help="Run and verify the exact registered plan.")
    parser.add_argument("--output", type=Path, help="Write the plan or verified result to a new JSON file.")
    args = parser.parse_args()
    if args.output and args.output.exists():
        parser.error("Choose a new output path.")
    url = database_url()
    if args.register:
        plan = register(url)
        payload = {"experiment_id": EXPERIMENT_ID, "plan_sha256": digest(plan), "plan": plan}
    else:
        report, redemptions = record_results(url, args.run)
        payload = {"report": report, "redemptions": redemptions, "rollout_action": "NONE"}
    result = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        with args.output.open("x", encoding="utf-8") as file:
            file.write(result)
    print(result, end="")


if __name__ == "__main__":
    main()
