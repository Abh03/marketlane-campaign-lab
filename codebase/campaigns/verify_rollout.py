"""Check SC13 and SC19 with disposable PostgreSQL schemas and a SQLite copy."""

import os
import shutil
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from campaign_overlap import registration_conflict
from dashboard import create_app
from draft_store import connect, database_url
from evaluate_experiment import save_or_verify_evaluation
from inspect_beauty_audience import SOURCE
from register_experiment import digest, read_experiment, verify
from rollout import EMAIL_COST, advance, approve, dispatch, status
from simulate_experiment import BASELINE_RUN, SEED, persist, read_saved_results
from verify_evaluation_gates import seed_registration
from verify_marketing_questions import classroom_state
from verify_scenario_fixtures import fixture_database


RUN = "sim-batch4-qualified-fixture"
OFFER = "OF01-D10"
SKU = "SKU00001"
STOCK = "STK-SKU00001"
SUBSIDY = 12186
COST = SUBSIDY + EMAIL_COST


def sql_change(source, query, *args):
    with closing(sqlite3.connect(source)) as db, db:
        return db.execute(query, args).rowcount


def seed(url, baseline, assignments, traces, source, *, budget, offer_cap=None, offered=True):
    experiment = deepcopy(baseline)
    plan, draft = experiment["plan"], experiment["draft_snapshot"]
    if offered:
        if offer_cap is not None:
            sql_change(source, "UPDATE offer_catalog SET budget_limit_inr = ? WHERE offer_id = ?", offer_cap, OFFER)
        with closing(sqlite3.connect(source)) as db:
            db.row_factory = sqlite3.Row
            terms = dict(db.execute("SELECT * FROM offer_catalog WHERE offer_id = ?", (OFFER,)).fetchone())
        plan["offer_id"] = draft["offer_id"] = OFFER
        plan["rollout_offer"] = {"sku": SKU, "terms": terms}
        for variant in draft["variants"].values():
            variant["body"] = "10% off eligible Beauty baskets. Minimum INR 500, maximum INR 200. Simulated offer."
        plan["draft_sha256"] = digest(draft)
        # Freeze the offer wording in the assigned treatment messages as well.
        assignments = [dict(row, body=draft["variants"][row["arm"]]["body"]) if row["arm"] in ("A", "B")
                       else row for row in assignments]
        plan["assignments_sha256"] = digest(assignments)
    seed_registration(url, experiment, assignments)
    purchase_time = (datetime.fromisoformat(plan["eligible_as_of"]) + timedelta(days=1)).astimezone(timezone.utc)
    events = []
    for arm, purchases in (("A", 90), ("B", 10), ("CONTROL", 20)):
        customers = [row["customer_id"] for row in assignments if row["arm"] == arm][:purchases]
        for customer in customers:
            events.append({"event_id": f"batch4-purchase-{customer}", "customer_id": customer,
                           "event_type": "PURCHASED", "occurred_at": purchase_time.isoformat(),
                           "purchase_event_id": None, "details": {"gross_paise": 121858,
                           "discount_paise": SUBSIDY if offered and arm == "A" else 0, "cogs_paise": 60000,
                           "fulfilment_paise": 10000, "origin": "organic"}})
    events.sort(key=lambda row: row["event_id"])
    at = datetime.fromisoformat(plan["refund_maturity_end_exclusive"])
    persist(url, RUN, SEED, "disposable-batch4-fixture", traces, events, outcomes_through_exclusive=at)
    with connect(url) as db:
        report = save_or_verify_evaluation(db, RUN)
    assert report["qualifying_variants"] == ["A"] and report["rollout_status"] == "PENDING_HUMAN_APPROVAL", report
    assert denied(approve, url, RUN, "B", budget, at, message="did not qualify")
    assert denied(advance, url, at, source=source, message="remains on hold")
    version = approve(url, RUN, "A", budget, at)
    assert approve(url, RUN, "A", budget, at) == version
    assert denied(approve, url, RUN, "A", budget + 1, at, message="already frozen")
    with connect(url) as db:
        jobs = db.execute("SELECT customer_id, request_key FROM ml_rollout_jobs ORDER BY customer_id").fetchall()
    assert [job["customer_id"] for job in jobs] == [row["customer_id"] for row in assignments if row["arm"] == "ROLLOUT"]
    assert all(job["request_key"] == digest([report["experiment_id"], job["customer_id"], version]) for job in jobs)
    return at, jobs


def denied(fn, *args, message, **kwargs):
    try:
        fn(*args, **kwargs)
    except ValueError as exc:
        assert message in str(exc), exc
        return True
    raise AssertionError(f"{fn.__name__} unexpectedly succeeded")


def recorded(url, key):
    with connect(url) as db:
        return db.execute("""
            SELECT j.*, r.attempted_at, r.mode FROM ml_rollout_jobs j
            LEFT JOIN ml_rollout_receipts r USING (request_key) WHERE j.request_key = %s
        """, (key,)).fetchone()


def blocked(url, source, at, job, reason):
    key = job["request_key"]
    assert advance(url, at, source=source, request_key=key, finalize=True) == (key, "BLOCKED")
    observed = recorded(url, key)
    assert observed["reason"] == reason and observed["attempted_at"] is None, observed
    assert observed["reserved_at"] is None and observed["cost_paise"] == observed["subsidy_paise"] == 0, observed
    return observed["evidence"]


def check_offer(url, source, baseline, assignments, traces):
    at, jobs = seed(url, baseline, assignments, traces, source, budget=5 * COST)
    key = jobs[0]["request_key"]
    assert advance(url, at, source=source, request_key=key) == (key, "RESERVED")
    assert sql_change(source, "UPDATE product_inventory SET available_pieces = 0 WHERE stock_id = ?", STOCK) == 1
    assert blocked(url, source, at, jobs[0], "OUT_OF_STOCK")["stock_id"] == STOCK
    sql_change(source, "UPDATE product_inventory SET available_pieces = 897 WHERE stock_id = ?", STOCK)
    sql_change(source, "UPDATE offer_catalog SET discount_pct = 0.2 WHERE offer_id = ?", OFFER)
    blocked(url, source, at, jobs[1], "OFFER_TERMS_CHANGED")
    sql_change(source, "UPDATE offer_catalog SET discount_pct = 0.1 WHERE offer_id = ?", OFFER)
    sql_change(source, "UPDATE products SET list_price_inr = 499 WHERE sku = ?", SKU)
    blocked(url, source, at, jobs[2], "OFFER_PRODUCT_INELIGIBLE")
    sql_change(source, "UPDATE products SET list_price_inr = 1218.58 WHERE sku = ?", SKU)
    assert advance(url, datetime.fromisoformat("2026-01-31T10:00:00+05:30"), source=source,
                   request_key=jobs[3]["request_key"]) == (jobs[3]["request_key"], "RESERVED")
    blocked(url, source, datetime.fromisoformat("2026-02-01T10:00:00+05:30"), jobs[3], "OFFER_OUTSIDE_VALID_DATES")
    print("SC13: zero stock after reservation, changed terms, undersized basket, and expiry after reservation all blocked before a receipt.")


def check_offer_budget(url, source, baseline, assignments, traces):
    # Give the offer capacity for exactly one rollout after historical and experiment spend.
    with closing(sqlite3.connect(source)) as db:
        history = db.execute("""
            SELECT coalesce(sum(o.discount_inr), 0) FROM marketing_orders o
            JOIN campaign_deliveries d USING (delivery_id) JOIN message_variants v USING (variant_id, campaign_id)
            WHERE v.offer_id = ?
        """, (OFFER,)).fetchone()[0]
    at, jobs = seed(url, baseline, assignments, traces, source, budget=5 * COST,
                    offer_cap=round(history + (90 + 1) * SUBSIDY / 100, 2))
    key = jobs[0]["request_key"]
    assert advance(url, at, source=source, request_key=key) == (key, "RESERVED")
    evidence = blocked(url, source, at, jobs[1], "OFFER_BUDGET_EXHAUSTED")
    assert evidence["offer_budget_committed_paise"] == evidence["offer_budget_paise"], evidence
    assert advance(url, at, source=source, request_key=key, finalize=True) == (key, "SIMULATED")
    evidence = blocked(url, source, at, jobs[2], "OFFER_BUDGET_EXHAUSTED")
    assert evidence["proposed_subsidy_paise"] == SUBSIDY, evidence
    sql_change(source, "UPDATE offer_catalog SET budget_limit_inr = 100000 WHERE offer_id = ?", OFFER)
    print(f"SC13: history, experiment spend and one {SUBSIDY}-paise subsidy exhausted the catalog budget. Both a pending reservation and a completed receipt blocked a second subsidy.")


def run_workers(url, source, at, key, *, withdrawn_key=None, terminal="SIMULATED"):
    # A fresh interpreter starts two independent workers after the parent has committed a checkpoint.
    check = """
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Barrier
import os, sys
from rollout import advance
url = os.environ['MARKETLANE_DATABASE_URL']
source = Path(sys.argv[1])
at = datetime.fromisoformat(sys.argv[2])
key = sys.argv[3]
terminal = sys.argv[4]
if len(sys.argv) > 5:
    withdrawn = sys.argv[5]
    assert advance(url, at, request_key=withdrawn, finalize=True, source=source) == (withdrawn, 'BLOCKED')
if terminal == 'SIMULATED':
    assert advance(url, at, request_key=key, source=source) in {(key, 'RESERVED'), (key, 'SIMULATED')}
barrier = Barrier(2, timeout=15)
def work():
    barrier.wait()
    return advance(url, at, request_key=key, finalize=True, source=source)
with ThreadPoolExecutor(max_workers=2) as pool:
    first, second = pool.submit(work), pool.submit(work)
    assert first.result() == second.result() == (key, terminal)
"""
    command = [sys.executable, "-B", "-c", check, str(source), at.isoformat(), key, terminal]
    if withdrawn_key is not None:
        command.append(withdrawn_key)
    result = subprocess.run(command,
                            cwd=Path(__file__).parent, env={**os.environ, "MARKETLANE_DATABASE_URL": url},
                            capture_output=True, text=True, encoding="utf-8", timeout=45)
    assert result.returncode == 0, result.stderr


def check_restart(url, source, baseline, assignments, traces):
    at, jobs = seed(url, baseline, assignments, traces, source, budget=COST)
    key = jobs[0]["request_key"]
    assert dispatch(url, at, source=source, limit=1, checkpoint_only=True) == [{"request_key": key, "state": "RESERVED"}]
    checkpoint = recorded(url, key)
    assert checkpoint["cost_paise"] == COST and checkpoint["stock_sku"] == SKU
    assert checkpoint["reserved_at"] == at and checkpoint["attempted_at"] is None
    # A different job cannot spend the budget while the first worker is between transactions.
    assert blocked(url, source, at, jobs[1], "APPROVED_BUDGET_EXHAUSTED")["budget_committed_paise"] == COST
    restart_at = at + timedelta(minutes=1)
    run_workers(url, source, restart_at, key)
    assert advance(url, restart_at, source=source, request_key=key, finalize=True) == (key, "SIMULATED")
    receipt = recorded(url, key)
    assert receipt["mode"] == "SIMULATED" and receipt["attempted_at"] == restart_at and receipt["reserved_at"] == at
    with connect(url) as db:
        receipts = db.execute("SELECT request_key FROM ml_rollout_receipts").fetchall()
        committed = db.execute("SELECT sum(cost_paise) AS cost FROM ml_rollout_jobs").fetchone()["cost"]
    assert receipts == [{"request_key": key}] and committed == COST
    app = create_app(url)
    app.state.database_url = url
    client = TestClient(app, base_url="http://localhost")
    page = client.get("/experiment", params={"run_id": RUN})
    assert page.status_code == 200 and "Simulated rollout approved" in page.text and "Simulated attempts" in page.text
    print(f"SC19: two workers in a fresh process resumed one saved key and recorded exactly one simulated receipt. Committed budget stayed at {COST} paise.")


def check_opt_out_restart_budget(url, source, baseline, assignments, traces):
    at, jobs = seed(url, baseline, assignments, traces, source, budget=COST)
    withdrawn, replacement, over_budget = jobs[:3]
    withdrawn_key = withdrawn["request_key"]
    replacement_key = replacement["request_key"]
    assert dispatch(url, at, source=source, limit=1, checkpoint_only=True) == [
        {"request_key": withdrawn_key, "state": "RESERVED"}
    ]
    checkpoint = recorded(url, withdrawn_key)
    assert checkpoint["state"] == "RESERVED" and checkpoint["cost_paise"] == COST
    assert checkpoint["subsidy_paise"] == SUBSIDY and checkpoint["attempted_at"] is None

    restart_at = at + timedelta(minutes=1)
    assert sql_change(source, """
        UPDATE channel_consents SET status = 'OPTED_OUT', effective_at = ?
        WHERE customer_id = ? AND channel = 'EMAIL' AND status = 'OPTED_IN'
    """, restart_at.strftime("%Y-%m-%d %H:%M:%S"), withdrawn["customer_id"]) == 1
    run_workers(url, source, restart_at, replacement_key, withdrawn_key=withdrawn_key)

    blocked(url, source, restart_at, withdrawn, "EMAIL_CONSENT_REQUIRED")
    receipt = recorded(url, replacement_key)
    assert receipt["attempted_at"] == restart_at and receipt["mode"] == "SIMULATED"
    assert receipt["cost_paise"] == COST and receipt["subsidy_paise"] == SUBSIDY
    evidence = blocked(url, source, restart_at, over_budget, "APPROVED_BUDGET_EXHAUSTED")
    assert evidence["approved_budget_paise"] == evidence["budget_committed_paise"] == COST
    # Drain the remaining jobs before testing a later retry of the complete queue.
    dispatch(url, restart_at, source=source, limit=len(jobs))

    def saved_rows():
        with connect(url) as db:
            db.execute("SET TRANSACTION READ ONLY")
            rows = db.execute("SELECT * FROM ml_rollout_jobs ORDER BY request_key").fetchall()
            receipts = db.execute("SELECT * FROM ml_rollout_receipts ORDER BY request_key").fetchall()
            return rows, receipts

    final_jobs, receipts = saved_rows()
    assert len(receipts) == 1 and receipts[0]["request_key"] == replacement_key
    assert sum(row["cost_paise"] for row in final_jobs) == COST
    assert sum(row["subsidy_paise"] for row in final_jobs) == SUBSIDY
    assert sum(row["reason"] == "EMAIL_CONSENT_REQUIRED" for row in final_jobs) == 1
    assert sum(row["reason"] == "APPROVED_BUDGET_EXHAUSTED" for row in final_jobs) == len(jobs) - 2
    run_workers(url, source, restart_at + timedelta(minutes=1), replacement_key)
    assert dispatch(url, restart_at + timedelta(minutes=1), source=source, limit=len(jobs)) == []
    assert saved_rows() == (final_jobs, receipts)
    print(f"SC13/SC19 combined: withdrawal released the {COST}-paise reservation after restart. "
          f"One replacement receipt used the budget, {len(jobs) - 2} jobs were blocked by budget, "
          "and retries preserved all saved rows and receipt timestamps.")


def check_stock_race(url, source, baseline, assignments, traces):
    at, jobs = seed(url, baseline, assignments, traces, source, budget=5 * COST)
    sql_change(source, "UPDATE product_inventory SET available_pieces = 1 WHERE stock_id = ?", STOCK)
    barrier = Barrier(2, timeout=15)

    def reserve(job):
        barrier.wait()
        return advance(url, at, source=source, request_key=job["request_key"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(reserve, jobs[:2]))
    assert sorted(state for _, state in results) == ["BLOCKED", "RESERVED"], results
    key = next(key for key, state in results if state == "RESERVED")
    assert advance(url, at, source=source, request_key=key, finalize=True) == (key, "SIMULATED")
    blocked(url, source, at, jobs[2], "OUT_OF_STOCK")
    print("SC13/SC19: two customers competed for one piece of stock. One reserved and dispatched. The other was blocked.")


def add_history(source, customer, at, *, amount):
    with closing(sqlite3.connect(source)) as db, db:
        email = db.execute("""
            SELECT campaign_id, variant_id FROM message_variants WHERE channel = 'EMAIL' ORDER BY variant_id LIMIT 1
        """).fetchone()
        when = at.strftime("%Y-%m-%d %H:%M:%S")
        db.executemany("INSERT INTO campaign_deliveries VALUES (?, ?, ?, ?, ?, ?, 'ACCEPTED', ?, 0.08, 'SIMULATED')",
                       [(f"batch4-{customer}-{n}", *email, customer, when, when, f"batch4-request-{customer}-{n}")
                        for n in range(amount)])


def check_frequency(url, source, baseline, assignments, traces):
    at, jobs = seed(url, baseline, assignments, traces, source, budget=5 * EMAIL_COST, offered=False)
    key = jobs[0]["request_key"]
    customer = jobs[0]["customer_id"]
    add_history(source, customer, at - timedelta(days=7), amount=1)
    assert advance(url, at, source=source, request_key=key) == (key, "RESERVED")
    evidence = recorded(url, key)["evidence"]
    assert evidence["historical_delivery_ids"] == [f"batch4-{customer}-0"]
    # Add a second recent contact after the worker checkpoint and before final dispatch.
    sql_change(source, "UPDATE campaign_deliveries SET sent_at = ? WHERE delivery_id = ?",
               (at - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S"), f"batch4-{customer}-0")
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("""
            INSERT INTO campaign_deliveries SELECT delivery_id || '-late', campaign_id, variant_id,
                customer_id, assigned_at, sent_at, provider_status, provider_request_id || '-late', contact_cost_inr, mode
            FROM campaign_deliveries WHERE delivery_id = ?
        """, (f"batch4-{customer}-0",))
    assert len(blocked(url, source, at, jobs[0], "FREQUENCY_CAP")["historical_delivery_ids"]) == 2
    sql_change(source, "UPDATE channel_consents SET status = 'OPTED_OUT' WHERE customer_id = ? AND channel = 'EMAIL'",
               jobs[1]["customer_id"])
    blocked(url, source, at, jobs[1], "EMAIL_CONSENT_REQUIRED")
    sql_change(source, "UPDATE channel_consents SET endpoint_alias = 'invalid@example.com' WHERE customer_id = ? AND channel = 'EMAIL'",
               jobs[2]["customer_id"])
    blocked(url, source, at, jobs[2], "INVALID_SIMULATED_ENDPOINT")
    shared_customer = jobs[4]["customer_id"]
    add_history(source, shared_customer, at - timedelta(hours=1), amount=1)
    seed_other_campaign_reservation(url, shared_customer, at)
    evidence = blocked(url, source, at, jobs[4], "FREQUENCY_CAP")
    assert evidence["rollout_contact_keys"] == ["other-campaign-reservation"], evidence
    print("SC19: two recent contacts block dispatch and release budget. Another campaign's reservation counts toward the same cap. Opt-out and endpoint checks also passed.")


def check_quiet_hours(url, source, baseline, assignments, traces):
    at, jobs = seed(url, baseline, assignments, traces, source, budget=EMAIL_COST, offered=False)
    late = at.replace(hour=23)
    due = (late + timedelta(days=1)).replace(hour=8)
    for job in jobs[:3]:
        sql_change(source, "UPDATE customer_preferences SET quiet_start_hour = 21, quiet_end_hour = 8 WHERE customer_id = ?",
                   job["customer_id"])
        key = job["request_key"]
        assert advance(url, late, source=source, request_key=key) == (key, "QUEUED")
        saved = recorded(url, key)
        assert saved["scheduled_for"] == due and saved["attempted_at"] is None and saved["cost_paise"] == 0
        assert advance(url, due - timedelta(seconds=1), source=source, request_key=key, finalize=True) == (key, "QUEUED")
        assert recorded(url, key) == saved
    sql_change(source, "UPDATE channel_consents SET status = 'OPTED_OUT' WHERE customer_id = ? AND channel = 'EMAIL'",
               jobs[1]["customer_id"])
    key = jobs[0]["request_key"]
    run_workers(url, source, due, key)
    completed = recorded(url, key)
    assert completed["attempted_at"] == due and completed["scheduled_for"] is None
    blocked(url, source, due, jobs[1], "EMAIL_CONSENT_REQUIRED")
    blocked(url, source, due, jobs[2], "APPROVED_BUDGET_EXHAUSTED")
    assert advance(url, due + timedelta(minutes=1), source=source, request_key=key, finalize=True) == (key, "SIMULATED")
    assert recorded(url, key) == completed
    print("SC14: the 23:00 queue resumed at 08:00 after restart. Two workers saved one attempt, an opt-out was blocked, and the next job hit the rechecked budget cap.")


def check_overlap(url, source, baseline, assignments, traces):
    at, jobs = seed(url, baseline, assignments, traces, source, budget=2 * EMAIL_COST, offered=False)
    first, second = jobs[:2]
    key = first["request_key"]
    assert advance(url, at, source=source, request_key=key) == (key, "RESERVED")
    end = at + timedelta(days=14)
    later = {**baseline["plan"], "eligible_as_of": at.isoformat(), "refund_maturity_end_exclusive": end.isoformat()}
    with connect(url) as db:
        assert registration_conflict(db, "other-window", later, assignments) is None
        assert registration_conflict(db, "conflicted-window", baseline["plan"], assignments)
        # Model an already registered next campaign whose protected window opens before finalization.
        db.execute("""
            INSERT INTO ml_experiments (experiment_id, plan, draft_snapshot)
            SELECT 'next-window', %s, draft_snapshot FROM ml_experiments WHERE experiment_id = %s
        """, (Jsonb(later), baseline["experiment_id"]))
        with db.cursor() as cursor:
            cursor.executemany("""
                INSERT INTO ml_experiment_assignments (experiment_id, customer_id, arm) VALUES ('next-window', %s, %s)
            """, [(first["customer_id"], "CONTROL"), (second["customer_id"], "ROLLOUT")])
    run_workers(url, source, at + timedelta(minutes=1), key, terminal="BLOCKED")
    assert blocked(url, source, at + timedelta(minutes=1), first, "ACTIVE_CAMPAIGN_PROTECTION")["arm"] == "CONTROL"
    assert blocked(url, source, at + timedelta(minutes=1), second, "ACTIVE_CAMPAIGN_PROTECTION")["arm"] == "ROLLOUT"
    # Existing data may contain an overlapping plan. New attempts must still fail before being saved.
    event = {"customer_id": first["customer_id"], "event_type": "EMAIL_ATTEMPTED",
             "occurred_at": (at + timedelta(minutes=1)).isoformat()}
    assert denied(persist, url, "overlap-probe", SEED, "probe", [], [event],
                  outcomes_through_exclusive=end, message="Simulation paused")
    exposed = jobs[2]
    assert dispatch(url, at + timedelta(minutes=1), source=source, limit=1) == [
        {"request_key": exposed["request_key"], "state": "SIMULATED"}
    ]
    with connect(url) as db:
        assert not db.execute("SELECT 1 FROM ml_simulation_runs WHERE run_id = 'overlap-probe'").fetchone()
        assert registration_conflict(db, "backdated-window", later,
                                     [dict(customer_id=exposed["customer_id"], arm="CONTROL")]) == (
            "Another campaign already contacted proposed control or reserve customers during this lab window."
        )
    print("Overlap: adjacent windows were allowed; active control and reserve both blocked simulated dispatch after restart with zero committed cost. An overlapping simulation write was rejected.")


def seed_other_campaign_reservation(url, customer, at):
    """Import another campaign's checkpoint to test the shared contact limit."""
    with connect(url) as db:
        db.execute("""
            INSERT INTO ml_experiments (experiment_id, plan, draft_snapshot)
            SELECT 'other-campaign', x.plan, x.draft_snapshot FROM ml_experiments x
            JOIN ml_rollout_approvals a USING (experiment_id)
        """)
        db.execute("""
            INSERT INTO ml_experiment_assignments (experiment_id, customer_id, arm)
            VALUES ('other-campaign', %s, 'ROLLOUT')
        """, (customer,))
        db.execute("""
            INSERT INTO ml_simulation_runs (run_id, experiment_id, mode, policy_version, seed, policy,
                input_sha256, results_sha256, outcomes_through_exclusive)
            SELECT 'other-run', 'other-campaign', mode, policy_version, seed, policy,
                input_sha256, results_sha256, outcomes_through_exclusive FROM ml_simulation_runs WHERE run_id = %s
        """, (RUN,))
        db.execute("""
            INSERT INTO ml_rollout_approvals (experiment_id, run_id, variant, message_version, plan_sha256,
                evaluation_sha256, approved_at, budget_paise, message)
            SELECT 'other-campaign', 'other-run', variant, message_version, plan_sha256, evaluation_sha256,
                approved_at, budget_paise, message FROM ml_rollout_approvals WHERE run_id = %s
        """, (RUN,))
        db.execute("""
            INSERT INTO ml_rollout_jobs (request_key, experiment_id, customer_id, state, checked_at, reserved_at, cost_paise)
            VALUES ('other-campaign-reservation', 'other-campaign', %s, 'RESERVED', %s, %s, %s)
        """, (customer, at, at, EMAIL_COST))


def main():
    url = database_url()
    with connect(url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        baseline = read_experiment(db)
        assignments = verify(db, baseline)
        traces, _ = read_saved_results(db, BASELINE_RUN)
        saved = save_or_verify_evaluation(db, BASELINE_RUN, verify_only=True)
        classroom = classroom_state(db)
        assert saved["rollout_status"] == "HOLD" and saved["rollout_reserve"] == 83
        assert classroom["classmates"] == classroom["approvals"] == classroom["classmate_sends"] == 0
        assert status(db)["status"] == "HOLD"
    checks = (check_offer, check_offer_budget, check_restart, check_opt_out_restart_budget, check_stock_race,
              check_frequency, check_quiet_hours, check_overlap)
    with TemporaryDirectory(prefix="marketlane-batch4-") as folder:
        for check in checks:
            source = Path(folder) / f"{check.__name__}.sqlite3"
            shutil.copyfile(SOURCE, source)
            with fixture_database(url) as disposable:
                check(disposable, source, baseline, assignments, traces)
    with connect(url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        assert save_or_verify_evaluation(db, BASELINE_RUN, verify_only=True) == saved
        assert status(db)["status"] == "HOLD" and classroom_state(db) == classroom
    print("Baseline verified before and after: 83 on HOLD, zero classmate recipients/approvals/sends, personal rehearsal unchanged.")


if __name__ == "__main__":
    main()
