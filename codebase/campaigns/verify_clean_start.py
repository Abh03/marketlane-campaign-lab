"""Verify the synthetic dashboard from a new PostgreSQL database and the student-pack snapshot."""

import argparse
import csv
import hashlib
import os
import secrets
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from draft_store import connect, database_url
from inspect_beauty_audience import SOURCE
from staff import ROLES, create_account
from verify_dashboard_rollout import held_state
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
    if fields.get("host") not in {"localhost", "127.0.0.1", "::1"} or fields.get("hostaddr"):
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


def staff_clients(origin, password):
    clients = {}
    for role in ROLES:
        client = httpx.Client(base_url=origin, headers={"Origin": origin}, timeout=90, trust_env=False)
        clients[role] = client
        reply = client.post("/staff/sign-in", data={"username": role.lower(), "password": password})
        assert reply.status_code == 303, (role, reply.status_code)
    return clients


def open_page(client, path, text):
    page = client.get(path)
    assert page.status_code == 200 and text in page.text, (path, page.status_code, text)
    return page.text


def post(client, path, fields, *, expected=303):
    response = client.post(path, data=fields)
    assert response.status_code == expected, (path, response.status_code, expected)
    return response


def run_new_campaign(clients, url, live_ai):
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
        assert run["plan"]["counts"]["A"] == int(design["per_arm"])
        assert not db.execute("""
            SELECT 1 FROM ml_simulation_events s JOIN ml_experiment_assignments a USING (customer_id)
            WHERE s.run_id = %s AND a.experiment_id = %s AND a.arm IN ('CONTROL', 'ROLLOUT')
              AND s.event_type = 'EMAIL_ATTEMPTED'
        """, (run["run_id"], experiment_id)).fetchone()
    report = run["report"]
    expected = "Ready for rollout review" if report["qualifying_variants"] else "Rollout on hold"
    open_page(viewer, page, expected)
    open_page(viewer, result_url, run["run_id"])
    print(f"Fresh campaign {experiment_id} used {run['run_id']} and reached {expected.lower()}.")
    return page, result_url, run["run_id"], report


def verify_rollout(clients, url, campaign_url, experiment, variant, *, fixture=False):
    path = f"/campaigns/rollout/{experiment}"
    approver, manager, viewer = (clients[role] for role in ("APPROVER", "MANAGER", "VIEWER"))
    open_page(approver, campaign_url, "Ready for rollout review")
    page = open_page(approver, path, "Demo fixture" if fixture else "Awaiting rollout approval")
    fields = form_fields(page, ("at", "budget"))
    assert datetime.fromisoformat(fields["at"]).year == 2026
    approval = {**fields, "variant": variant}
    post(manager, f"{path}/approve", approval, expected=403)
    post(approver, f"{path}/approve", approval)
    open_page(manager, campaign_url, "Simulated rollout approved")
    open_page(manager, path, "Process entire simulated queue")
    queue = {"at": fields["at"], "operation": "process-all"}
    post(viewer, f"{path}/queue", queue, expected=403)
    started = time.monotonic()
    post(manager, f"{path}/queue", queue)
    elapsed = time.monotonic() - started
    first = verdict_totals(url, experiment)
    post(manager, f"{path}/queue", queue)
    open_page(viewer, campaign_url, "Simulated rollout complete")
    assert first == verdict_totals(url, experiment)
    assert set(first) <= {("SIMULATED", "SIMULATED"), ("BLOCKED", None)}
    if fixture:
        assert first == {("SIMULATED", "SIMULATED"): 3, ("BLOCKED", None): 7}, first
    attempts = first.get(("SIMULATED", "SIMULATED"), 0)
    blocked = first.get(("BLOCKED", None), 0)
    assert attempts > 0
    print(f"{experiment} recorded {attempts} simulated attempts and {blocked} blocks in {elapsed:.1f} s. Retry added no receipts.")
    return attempts + blocked


def verdict_totals(url, experiment):
    with connect(url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        records = db.execute("""
            SELECT j.state, r.mode, count(*) AS customers
            FROM ml_rollout_jobs j LEFT JOIN ml_rollout_receipts r USING (request_key)
            WHERE j.experiment_id = %s GROUP BY j.state, r.mode
        """, (experiment,)).fetchall()
        for table in ("ml_classroom_recipients", "ml_classroom_deliveries"):
            assert not db.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier(table))).fetchone()
        return {(row["state"], row["mode"]): row["customers"] for row in records}


def verify_fixture_rollout(clients, url, env):
    script = Path(__file__).with_name("verify_dashboard_rollout.py")
    # Use the labelled qualifying fixture without changing the clean campaign's actual result.
    code = ("from verify_dashboard_rollout import seed_walkthrough; "
            "from draft_store import database_url; seed_walkthrough(database_url())")
    subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", code], cwd=script.parent,
                   env=env, check=True, timeout=120)
    demo_id = UUID("ffc7505b-02b4-4fb1-8083-3fa0e3a2369a")
    verify_rollout(clients, url, f"/campaigns/{demo_id}", f"campaign-{demo_id.hex}-r1", "A", fixture=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-ai", action="store_true", help="Also verify draft suggestions with the configured model.")
    args = parser.parse_args()
    base = database_url()
    before = held_state(base)
    with fresh_database(base) as url, TemporaryDirectory(prefix="marketlane-clean-start-") as temporary:
        workspace = Path(temporary)
        groups = workspace / "groups"
        env = {**os.environ, "MARKETLANE_DATABASE_URL": url, "MARKETLANE_SEGMENT_OUTPUT_DIR": str(groups)}
        env.pop("MARKETLANE_SYNTHETIC_SCHEMA", None)
        password = secrets.token_urlsafe(32)
        with connect(url) as db:
            table = db.execute("SELECT to_regclass('ml_campaigns') AS campaigns").fetchone()
            assert table["campaigns"] is None and not groups.exists()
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
            clients = staff_clients(origin, password)
            try:
                campaign, result, run_id, report = run_new_campaign(clients, url, args.live_ai)
                if report["qualifying_variants"]:
                    processed = verify_rollout(clients, url, campaign, report["experiment_id"], report["qualifying_variants"][0])
                    assert processed == report["rollout_reserve"]
                else:
                    verify_fixture_rollout(clients, url, env)
                response = clients["MANAGER"].post("/api/classroom/classmates/send", json={"alias": "fixture"})
                assert response.status_code == 403 and "disabled" in response.text
            finally:
                for client in clients.values():
                    client.close()
        with dashboard_process(port, env, log) as (origin, second_pid):
            assert second_pid != first_pid
            with httpx.Client(base_url=origin, headers={"Origin": origin}, trust_env=False) as viewer:
                post(viewer, "/staff/sign-in", {"username": "viewer", "password": password})
                open_page(viewer, campaign, "Next step")
                open_page(viewer, result, run_id)
                if report["qualifying_variants"]:
                    open_page(viewer, campaign, "Simulated rollout complete")
        with SOURCE.open("rb") as snapshot:
            assert hashlib.file_digest(snapshot, "sha256").hexdigest() == source_hash
    assert held_state(base) == before
    print("Restart retained the test campaign and its decision. The original source, both rollout holds and classroom records matched before and after.")


if __name__ == "__main__":
    main()
