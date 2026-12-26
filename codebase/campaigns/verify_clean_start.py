"""Verify the synthetic dashboard from a new PostgreSQL database and the student-pack snapshot."""

import argparse
import csv
import hashlib
import os
import secrets
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from draft_store import connect, database_url
from inspect_beauty_audience import SOURCE
from rollout import EMAIL_COST
from rollout_routes import DEMO_ID
from staff import ROLES, create_account
from verify_hosted_postgres import local_port


class Fields(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.values = {}
        self.textarea = None
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        name = attributes.get("name")
        if name and tag == "input":
            self.values[name] = attributes.get("value", "")
        if name and tag == "textarea":
            self.textarea = name
            self.values[name] = ""

    def handle_endtag(self, tag):
        if tag == "textarea":
            self.textarea = None

    def handle_data(self, data):
        if self.textarea:
            self.values[self.textarea] += data


def form_fields(page, keys):
    values = Fields(page).values
    return {key: values[key] for key in keys}


@contextmanager
def fresh_database(base):
    fields = conninfo_to_dict(base)
    if fields.get("host") not in {"localhost", "127.0.0.1", "::1"} or fields.get("hostaddr") or fields.get("service"):
        raise ValueError("The clean-start check needs a local PostgreSQL account with CREATE DATABASE access.")
    name = f"ml_clean_start_{uuid4().hex}"
    with psycopg.connect(base, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
        try:
            yield make_conninfo(base, dbname=name)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


@contextmanager
def dashboard_process(port, env, log_path):
    script = Path(__file__).with_name("dashboard.py")
    args = [sys.executable, "-B", "-X", "utf8", str(script), "--synthetic", "--port", str(port)]
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(args, env=env, stdout=log, stderr=log)
        try:
            origin = f"http://127.0.0.1:{port}"
            with httpx.Client(base_url=origin, headers={"Origin": origin}, timeout=2, trust_env=False) as client:
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError("Clean dashboard exited during startup. Check its local verification log.")
                    try:
                        if client.get("/openapi.json").status_code == 200:
                            break
                    except httpx.TransportError:
                        time.sleep(0.25)
                else:
                    raise RuntimeError("Clean dashboard did not start within 60 seconds.")
            yield origin, process.pid
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


@contextmanager
def staff_clients(origin, password, roles=ROLES):
    with ExitStack() as stack:
        clients = {}
        for role in roles:
            client = stack.enter_context(httpx.Client(base_url=origin, headers={"Origin": origin},
                                                      timeout=90, trust_env=False))
            post(client, "/staff/sign-in", {"username": role.lower(), "password": password})
            clients[role] = client
        yield clients


def open_page(client, path, text):
    page = client.get(path)
    assert page.status_code == 200 and text in page.text, (path, page.status_code, text)
    return page.text


def post(client, path, fields, *, expected=303):
    response = client.post(path, data=fields)
    assert response.status_code == expected, (path, response.status_code, expected)
    return response


def verify_hold(clients, url, live_ai):
    analyst, manager, approver, viewer = (clients[role] for role in ("ANALYST", "MANAGER", "APPROVER", "VIEWER"))
    open_page(analyst, "/campaigns", "No campaigns have been created")
    assert "Customer groups rebuilt" not in analyst.get("/campaigns?groups=verified").text
    open_page(analyst, "/campaigns/new", "Fill starter emails")
    assert viewer.post("/campaigns/customer-groups").status_code == 403
    result = post(manager, "/campaigns/customer-groups", {})
    open_page(manager, result.headers["location"], "Customer groups rebuilt from the student pack")
    suggestion = {"group_id": "group_3", "suggestion": "starter"}
    post(viewer, "/campaigns/suggest-draft", suggestion, expected=403)
    draft = post(analyst, "/campaigns/suggest-draft", suggestion, expected=200)
    assert "Starter emails are ready" in draft.text
    if live_ai:
        ai_draft = post(analyst, "/campaigns/suggest-draft", {**suggestion, "suggestion": "ai"}, expected=200)
        assert "AI draft ready" in ai_draft.text
        ai_fields = form_fields(ai_draft.text, ("objective", "subject_A", "body_A", "subject_B", "body_B"))
        ai_page = post(analyst, "/campaigns", {**ai_fields, "name": "AI-drafted campaign check", "group_id": "group_3"})
        open_page(analyst, ai_page.headers["location"], "AI-drafted campaign check")
        print("The configured model also drafted two emails that passed the save checks.")
    fields = form_fields(draft.text, ("name", "objective", "subject_A", "body_A", "subject_B", "body_B"))
    fields.update(name="Small-sample hold check (synthetic)",
                  objective="Verify the hold decision with only two customers in each test arm.")
    page = post(analyst, "/campaigns", {**fields, "group_id": "group_3"}).headers["location"]
    path = urlsplit(page).path
    for role, action, expected_text in (
        ("MANAGER", "REQUEST_REVIEW", "A manager can request approval"),
        ("APPROVER", "APPROVE", "An approver can review the audience"),
        ("MANAGER", "SCHEDULE", "A manager can schedule the test plan"),
    ):
        open_page(clients[role], page, expected_text)
        post(viewer, f"{path}/action", {"action": action, "revision": 1}, expected=403)
        post(clients[role], f"{path}/action", {"action": action, "revision": 1})
    scheduled = open_page(manager, page, "A manager can register the test")
    design = form_fields(scheduled, ("revision", "per_arm", "control_pct", "lift_pct", "seed"))
    assert int(design["per_arm"]) > 2
    # Two customers per arm cannot meet the registered two-sided Fisher cutoff of 0.025.
    design["per_arm"] = "2"
    result_url = post(manager, f"{path}/experiment", design).headers["location"]
    experiment_id = parse_qs(urlsplit(result_url).query)["experiment_id"][0]
    open_page(analyst, page, "An analyst or manager can run the simulation")
    open_page(analyst, result_url, "Run saved simulation")
    simulation_url = f"/campaigns/experiments/{experiment_id}/simulate"
    post(viewer, simulation_url, {}, expected=403)
    post(analyst, simulation_url, {})
    post(analyst, simulation_url, {})
    with connect(url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        record = db.execute("""
            SELECT e.plan, s.run_id, r.report FROM ml_experiments e
            JOIN ml_simulation_runs s USING (experiment_id)
            JOIN ml_experiment_evaluations r USING (run_id) WHERE experiment_id = %s
        """, (experiment_id,)).fetchall()
        assert len(record) == 1, len(record)
        run = record[0]
        assert run["plan"]["simulation_version"] == "historical-email-simulator-v2"
        assert all(run["plan"]["counts"][arm] == 2 for arm in ("A", "B", "CONTROL"))
        assert not db.execute("""
            SELECT 1 FROM ml_simulation_events s JOIN ml_experiment_assignments a USING (customer_id)
            WHERE s.run_id = %s AND a.experiment_id = %s AND a.arm IN ('CONTROL', 'ROLLOUT')
              AND s.event_type = 'EMAIL_ATTEMPTED'
        """, (run["run_id"], experiment_id)).fetchone()
    report = run["report"]
    assert report["rollout_status"] == "HOLD" and not report["qualifying_variants"]
    assert all(not result["checks"]["statistical_evidence"] for result in report["comparisons_vs_control"].values())
    open_page(viewer, page, "Rollout on hold")
    open_page(viewer, result_url, run["run_id"])
    rollout = f"/campaigns/rollout/{experiment_id}"
    rejected = post(approver, f"{rollout}/approve", {
        "at": run["plan"]["refund_maturity_end_exclusive"][:16], "variant": "A",
        "budget": f"{EMAIL_COST / 100:.2f}",
    }, expected=409)
    assert "The rollout remains on hold" in rejected.text
    print(f"Small-sample campaign {experiment_id} reached HOLD in {run['run_id']}. The approver could not queue it.")
    return page, result_url, report


def prepare_fixture_rollout(clients, url, env):
    script = Path(__file__).with_name("verify_dashboard_rollout.py")
    # The walkthrough deliberately qualifies. Run its seeder with the new database and reconstructed groups.
    code = ("from verify_dashboard_rollout import seed_walkthrough; "
            "from draft_store import database_url; seed_walkthrough(database_url())")
    subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", code], cwd=script.parent,
                   env=env, check=True, timeout=120)
    experiment_id = f"campaign-{DEMO_ID.hex}-r1"
    campaign_url = f"/campaigns/{DEMO_ID}"
    path = f"/campaigns/rollout/{experiment_id}"
    approver, manager = (clients[role] for role in ("APPROVER", "MANAGER"))
    open_page(approver, campaign_url, "Ready for rollout review")
    page = open_page(approver, path, "Demo fixture")
    fields = form_fields(page, ("at", "budget"))
    approval = {**fields, "variant": "A"}
    post(manager, f"{path}/approve", approval, expected=403)
    post(approver, f"{path}/approve", approval)
    open_page(manager, campaign_url, "Simulated rollout approved")
    open_page(manager, path, "Process entire simulated queue")
    post(manager, f"{path}/queue", {"at": fields["at"], "operation": "reserve", "count": 1})
    jobs = rollout_rows(url, experiment_id)
    assert len(jobs) == 10 and sum(row["state"] == "RESERVED" for row in jobs) == 1
    assert all(row["mode"] is None and row["arm"] == "ROLLOUT" for row in jobs)
    return campaign_url, experiment_id, fields["at"], jobs


def rollout_rows(url, experiment_id):
    with connect(url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        return db.execute("""
            SELECT j.request_key, j.state, a.arm, r.mode, r.outcome, r.attempted_at
            FROM ml_rollout_jobs j LEFT JOIN ml_rollout_receipts r USING (request_key)
            JOIN ml_experiment_assignments a ON a.experiment_id = j.experiment_id AND a.customer_id = j.customer_id
            WHERE j.experiment_id = %s ORDER BY j.request_key
        """, (experiment_id,)).fetchall()


def complete_fixture_rollout(clients, url, campaign_url, experiment_id, at, checkpoint):
    viewer, manager = (clients[role] for role in ("VIEWER", "MANAGER"))
    assert rollout_rows(url, experiment_id) == checkpoint
    queue = f"/campaigns/rollout/{experiment_id}/queue"
    fields = {"at": at, "operation": "process-all"}
    post(viewer, queue, fields, expected=403)
    post(manager, queue, fields)
    final = rollout_rows(url, experiment_id)
    assert [row["request_key"] for row in final] == [row["request_key"] for row in checkpoint]
    assert all(row["arm"] == "ROLLOUT" for row in final)
    assert sum(row["state"] == "SIMULATED" and row["mode"] == "SIMULATED" for row in final) == 3
    assert sum(row["state"] == "BLOCKED" and row["mode"] is None for row in final) == 7
    post(manager, queue, fields)
    assert rollout_rows(url, experiment_id) == final
    open_page(viewer, campaign_url, "Simulated rollout complete")
    print("After restart, the approved fixture resumed its saved reservation: 3 simulated attempts, 7 blocked, no duplicate receipts on retry.")


def verify_no_live_activity(clients, url, report, *, live_ai):
    response = post(clients["VIEWER"], "/questions/campaigns", {
        "campaign": report["experiment_id"], "guide": "decision",
    }, expected=200)
    assert response.headers["X-MarketLane-Model-Calls"] == "0"
    assert report["run_id"] in response.text and "hold" in response.text.lower()
    with connect(url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        for name in ("ml_classroom_recipients", "ml_classroom_approvals", "ml_classroom_deliveries"):
            assert not db.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier(name))).fetchone()
        assert not db.execute("SELECT 1 FROM ml_rollout_approvals WHERE experiment_id = %s",
                              (report["experiment_id"],)).fetchone()
        if not live_ai:
            assert not db.execute("SELECT 1 FROM ml_model_attempts LIMIT 1").fetchone()
    assert rollout_rows(url, report["experiment_id"]) == []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-ai", action="store_true", help="Also verify draft suggestions with the configured model.")
    args = parser.parse_args()
    base = database_url()
    os.environ.pop("MARKETLANE_SYNTHETIC_SCHEMA", None)
    with fresh_database(base) as url, TemporaryDirectory(prefix="marketlane-clean-start-") as temporary:
        workspace = Path(temporary)
        groups = workspace / "groups"
        env = {**os.environ, "MARKETLANE_DATABASE_URL": url, "MARKETLANE_SEGMENT_OUTPUT_DIR": str(groups)}
        env.pop("MARKETLANE_RECIPIENT_URL", None)
        if not args.live_ai:
            env = {key: value for key, value in env.items() if not key.upper().endswith("_API_KEY")}
            env["MARKETLANE_AI_PROVIDER"] = "openai"  # Requires an explicit key and cannot start the Codex CLI.
        password = secrets.token_urlsafe(32)
        with psycopg.connect(url) as db:
            assert not db.execute("SELECT 1 FROM pg_tables WHERE schemaname = 'public' LIMIT 1").fetchone()
            assert not groups.exists()
        with SOURCE.open("rb") as snapshot:
            source_hash = hashlib.file_digest(snapshot, "sha256").hexdigest()
        port = local_port()
        log = Path(__file__).with_name("runtime") / "clean-start-dashboard.log"
        log.parent.mkdir(exist_ok=True)
        with dashboard_process(port, env, log) as (origin, first_pid):
            with (groups / "segment_assignments.csv").open(encoding="utf-8-sig", newline="") as exported:
                rows = list(csv.DictReader(exported))
            assert len({row["customer_id"] for row in rows}) == len(rows) == 5200
            assert len({row["segment_id"] for row in rows}) == 4
            print(f"Built 5,200 profiles and assignments from scratch in run {rows[0]['run_id']}.")
            with connect(url) as db:
                assert not db.execute("SELECT 1 FROM ml_experiments LIMIT 1").fetchone()
                for role in ROLES:
                    create_account(db, role.lower(), role, password)
            with staff_clients(origin, password) as clients:
                campaign, result, report = verify_hold(clients, url, args.live_ai)
                approved_fixture = prepare_fixture_rollout(clients, url, env)
                response = clients["MANAGER"].post("/api/classroom/classmates/send", json={"alias": "fixture"})
                assert response.status_code == 403 and "disabled" in response.text
        with dashboard_process(port, env, log) as (origin, second_pid):
            assert second_pid != first_pid
            with staff_clients(origin, password, ("VIEWER", "MANAGER")) as clients:
                open_page(clients["VIEWER"], campaign, "Rollout on hold")
                open_page(clients["VIEWER"], result, report["run_id"])
                complete_fixture_rollout(clients, url, *approved_fixture)
                verify_no_live_activity(clients, url, report, live_ai=args.live_ai)
        with SOURCE.open("rb") as snapshot:
            assert hashlib.file_digest(snapshot, "sha256").hexdigest() == source_hash
    print("The source snapshot was unchanged. The held campaign had no queued jobs and the guided answer used zero model calls.")
    if not args.live_ai:
        print("No model attempts or classroom records were created.")


if __name__ == "__main__":
    main()
