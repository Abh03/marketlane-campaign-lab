"""Save a synthetic campaign, restart the dashboard, and test viewer permissions."""

import argparse
import os
import secrets
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
from psycopg import sql

from draft_store import connect, database_url
from hosted_dashboard import SCHEMA, SCHEMA_ENV, hosted_url
from staff import create_account
from verify_dashboard_rollout import held_state


DEMO = {
    "name": "Hosted persistence check (synthetic)",
    "objective": "Verify a saved campaign revision survives an app restart.",
    "group_id": "group_3", "offer_id": "", "budget": "",
    "subject_A": "Revisit your everyday favorites", "body_A": "Browse familiar products from earlier routines.",
    "subject_B": "Find a fresh routine", "body_B": "Explore ideas for your next basket.",
}


@contextmanager
def dashboard_process(port, url, schema, local_check):
    script = Path(__file__).with_name("hosted_dashboard.py")
    arguments = [sys.executable, "-B", str(script), "--port", str(port)]
    env = os.environ.copy()
    env.pop(SCHEMA_ENV, None)
    if local_check:
        arguments.append("--local-check")
        env.update(MARKETLANE_LOCAL_CHECK_URL=url, MARKETLANE_LOCAL_CHECK_SCHEMA=schema)
    else:
        env["MARKETLANE_SUPABASE_DATABASE_URL"] = url
    origin = f"http://127.0.0.1:{port}"
    with TemporaryDirectory(prefix="marketlane-postgres-check-") as directory:
        with (Path(directory) / "dashboard.log").open("w+", encoding="utf-8") as log:
            process = subprocess.Popen(arguments, stdout=log, stderr=log, env=env)
            try:
                with httpx.Client(base_url=origin, headers={"Origin": origin}, timeout=20) as client:
                    deadline = time.monotonic() + 60
                    while time.monotonic() < deadline:
                        if process.poll() is not None:
                            raise RuntimeError("The demo dashboard exited before it was ready. Check the database connection and schema.")
                        try:
                            # Uvicorn serves this only after startup. The request itself needs no database connection.
                            if client.get("/openapi.json", timeout=1).status_code == 200:
                                break
                        except httpx.TransportError:
                            pass
                        time.sleep(0.25)
                    else:
                        raise RuntimeError("The demo dashboard did not become ready.")
                    yield client, process.pid
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)


def local_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def login(client, username, password):
    reply = client.post("/staff/sign-in", data={"username": username, "password": password})
    assert reply.status_code == 303, reply.status_code


def verify(url, schema, local_check):
    port = local_port()
    suffix = uuid4().hex[:12]
    analyst, viewer = f"fixture-analyst-{suffix}", f"fixture-viewer-{suffix}"
    password = secrets.token_urlsafe(48)
    with dashboard_process(port, url, schema, local_check) as (client, first_pid):
        with patch.dict(os.environ, {SCHEMA_ENV: schema}), connect(url) as db:
            assert db.execute("SELECT current_schema() AS schema").fetchone()["schema"] == schema
            for name, role in ((analyst, "ANALYST"), (viewer, "VIEWER")):
                create_account(db, name, role, password)
        login(client, analyst, password)
        save = client.post("/campaigns", data=DEMO)
        assert save.status_code == 303, save.status_code
        location = save.headers["location"]
        campaign_id = UUID(location.split("/")[-1].split("?")[0])
        assert DEMO["name"] in client.get(location).text
    with dashboard_process(port, url, schema, local_check) as (client, second_pid):
        assert second_pid != first_pid
        login(client, viewer, password)
        opened = client.get(location)
        assert opened.status_code == 200 and DEMO["name"] in opened.text and "Revision 1" in opened.text
        assert "Edit as new revision" not in opened.text
        edit = client.post(f"/campaigns/{campaign_id}/edit", data={**DEMO, "revision": "1", "role": "ANALYST"})
        assert edit.status_code == 403
        assert client.post("/api/draft/save", json={"revision": 0}).status_code == 403
        blocked_mail = client.post("/api/classroom/classmates/send", json={"alias": "synthetic-fixture"})
        assert blocked_mail.status_code == 403 and "disabled" in blocked_mail.text
        with patch.dict(os.environ, {SCHEMA_ENV: schema}), connect(url) as db:
            revisions = db.execute("SELECT revision, content FROM ml_campaign_versions WHERE campaign_id = %s",
                                   (campaign_id,)).fetchall()
            assert len(revisions) == 1 and revisions[0]["revision"] == 1 and revisions[0]["content"]["name"] == DEMO["name"]
            assert db.execute("""
                SELECT 1 FROM ml_staff_audit WHERE username = %s AND role = 'VIEWER'
                  AND outcome = 'DENIED' AND action = 'SAVE_CAMPAIGN' AND campaign_id = %s
            """, (viewer, campaign_id)).fetchone()
            assert not db.execute("SELECT 1 FROM ml_classroom_recipients LIMIT 1").fetchone()
            assert not db.execute("SELECT 1 FROM ml_classroom_deliveries LIMIT 1").fetchone()
    print(f"{'Isolated local PostgreSQL' if local_check else 'Supabase PostgreSQL'}: campaign {campaign_id}, revision 1, survived a dashboard process restart.")
    print("Viewer read the saved revision. The edit returned HTTP 403, left one revision, and wrote a denial audit row. Classroom send was blocked.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-check", action="store_true", help="Rehearse in a disposable local schema.")
    args = parser.parse_args()
    local = database_url()
    before = held_state(local)
    if args.local_check:
        schema = f"ml_hosted_check_{uuid4().hex}"
        try:
            verify(local, schema, True)
        finally:
            with connect(local) as db:
                db.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
    else:
        try:
            url = hosted_url()
        except ValueError as error:
            parser.exit(1, f"{error}\n")
        verify(url, SCHEMA, False)
    assert held_state(local) == before
    print("Both saved rollout holds and all local classroom records matched before and after.")


if __name__ == "__main__":
    main()
