"""Verify staff permissions and the campaign builder against a disposable database."""

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID

from fastapi.testclient import TestClient
from psycopg.errors import RaiseException

from campaign_builder import campaign_state, campaign_version
from dashboard import create_app
from draft_store import connect, database_url
from inspect_beauty_audience import SOURCE
from rollout import status
from staff import COOKIE, ROLES, create_account
from verify_marketing_questions import classroom_state
from verify_scenario_fixtures import fixture_database


ORIGIN = "http://localhost"
HEADERS = {"Origin": ORIGIN}
PASSWORD = "Campaign-acceptance-fixture-only"
OFFER_DRAFT = {
    "name": "Beauty win-back", "objective": "Bring back customers who have ordered less recently.",
    "group_id": "group_3", "offer_id": "OF01-D10", "budget": "60000",
    "subject_A": "Revisit your everyday essentials", "body_A": "Find favorites to restock for your daily routine.",
    "subject_B": "Discover a different routine", "body_B": "Explore ideas for your next basket.",
}


def login(app, role):
    client = TestClient(app, base_url=ORIGIN, headers=HEADERS, follow_redirects=False)
    response = client.post("/staff/sign-in", data={"username": role.lower(), "password": PASSWORD})
    assert response.status_code == 303, response.text
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    return client


def create(client, form):
    response = client.post("/campaigns", data=form)
    assert response.status_code == 303, response.text
    return response.headers["location"].split("?", 1)[0]


def action(client, path, name, revision=1, **fields):
    return client.post(f"{path}/action", data={"action": name, "revision": revision, **fields})


def check_permissions(app, url, guest, clients):
    viewer, analyst, manager, approver = [clients[role] for role in ROLES]
    assert guest.get("/campaigns").headers["location"] == "/staff/sign-in"
    assert guest.post("/staff/sign-in", data={"username": "analyst", "password": "wrong"}).status_code == 401
    assert guest.post("/staff/sign-in", data={"username": "analyst", "password": PASSWORD},
                      headers={"Origin": "https://other.invalid"}).status_code == 403
    assert guest.post("/campaigns", data={**OFFER_DRAFT, "role": "MANAGER"}).status_code == 403
    assert viewer.post("/campaigns", data=OFFER_DRAFT).status_code == 403
    assert approver.post("/campaigns", data=OFFER_DRAFT).status_code == 403
    assert viewer.post("/api/draft/save", json={"revision": 0, "role": "MANAGER"}).status_code == 403
    assert viewer.post("/api/draft/generate", json={}).status_code == 403
    assert "New campaign" not in viewer.get("/campaigns").text
    assert "New campaign" in analyst.get("/campaigns").text
    assert manager.get("/campaigns/new").status_code == 200
    assert "Sign out" in viewer.get("/campaigns").text
    assert analyst.post("/campaigns", data=OFFER_DRAFT, headers={"Origin": "https://other.invalid"}).status_code == 403
    token = viewer.cookies[COOKIE]
    assert viewer.post("/staff/sign-out").status_code == 303
    replay = TestClient(app, base_url=ORIGIN, headers=HEADERS, cookies={COOKIE: token}, follow_redirects=False)
    assert replay.get("/campaigns").headers["location"] == "/staff/sign-in"
    clients["VIEWER"] = login(app, "VIEWER")
    with connect(url) as db:
        assert not db.execute("SELECT 1 FROM ml_campaigns").fetchone()
        assert not db.execute("SELECT 1 FROM ml_model_attempts").fetchone()
        denied = db.execute("SELECT role, action FROM ml_staff_audit WHERE outcome = 'DENIED'").fetchall()
        assert {("VIEWER", "SAVE_LEGACY_DRAFT"), ("GUEST", "SIGN_IN"), ("VIEWER", "GENERATE_LEGACY_DRAFT"),
                ("VIEWER", "SAVE_CAMPAIGN"), ("APPROVER", "SAVE_CAMPAIGN")} <= {(r["role"], r["action"]) for r in denied}
        assert not db.execute("SELECT 1 FROM ml_staff WHERE password_hash = %s", (PASSWORD,)).fetchone()
    original = analyst.get("/api/draft").json()
    saved = analyst.post("/api/draft/save", json={key: original[key] for key in ("copy", "revision", "generation_id")})
    assert saved.status_code == 200 and saved.json()["revision"] == 1, saved.text
    assert clients["VIEWER"].get("/api/draft").json()["revision"] == 1
    print("Staff: four roles sign in. Unauthorized writes, a false browser role and cross-origin submissions are blocked. Logout revokes the session. Denials persist.")


def check_builder(url, clients):
    viewer, analyst, manager, approver = [clients[role] for role in ROLES]
    for changes, expected in (({"body_A": "Take ninety percent off"}, "Remove claims"),
                              ({"offer_id": "BAD-OFFER"}, "student offer catalog"),
                              ({"budget": "100"}, "Enter a subsidy budget"),
                              ({"subject_B": OFFER_DRAFT["subject_A"]}, "different subjects"),
                              ({"offer_id": "", "budget": "10"}, "requires a catalog offer")):
        response = analyst.post("/campaigns", data={**OFFER_DRAFT, **changes})
        assert response.status_code == 422 and expected in response.text, response.text
    path = create(analyst, OFFER_DRAFT)
    cid = UUID(path.rsplit("/", 1)[1])
    draft = viewer.get(path)
    assert draft.status_code == 200 and "Beauty win-back" in draft.text and "10% off Beauty" in draft.text
    assert "min INR 500, max INR 200" in draft.text and "60000.00" in draft.text
    assert "Approve revision" not in draft.text and "Edit as new revision" not in draft.text
    audience = viewer.get(f"/campaigns/audience/group_3?status=excluded&campaign_id={cid}&revision=1")
    assert audience.status_code == 200 and "Open support case" in audience.text and "Missing email opt-in" in audience.text
    assert "@" not in audience.text
    assert action(analyst, path, "REQUEST_REVIEW").status_code == 403
    assert action(manager, path, "SCHEDULE").status_code == 409
    assert action(approver, path, "APPROVE").status_code == 409
    assert action(manager, path, "REQUEST_REVIEW").status_code == 303
    assert action(manager, path, "APPROVE").status_code == 403
    assert action(viewer, path, "APPROVE").status_code == 403
    assert action(approver, path, "APPROVE").status_code == 303
    assert action(approver, path, "APPROVE").status_code == 409
    assert action(manager, path, "SCHEDULE").status_code == 303
    page = viewer.get(path)
    assert "Scheduled · Revision 1" in page.text and "Test plan scheduled by manager" in page.text
    with connect(url) as db:
        before = campaign_version(db, cid, 1)
        assert before["actions"]["APPROVE"]["actor"] == "approver"
        frozen = before["actions"]["REQUEST_REVIEW"]["detail"]["audience"]
        assert len(frozen["members"]) == 1589 and sum(not r["reasons"] for r in frozen["members"]) == 1180
        assert before["actions"]["APPROVE"]["detail"]["audience_sha256"] == before["actions"]["REQUEST_REVIEW"]["detail"]["audience_sha256"]
    changed = analyst.post(f"{path}/edit", data={**OFFER_DRAFT, "revision": 1, "body_A": "Revisit the essentials you enjoy."})
    assert changed.status_code == 303 and changed.headers["location"].endswith("revision=2")
    assert "Draft · Revision 2" in viewer.get(path).text
    assert "Find favorites to restock" in viewer.get(f"{path}?revision=1").text
    assert action(approver, path, "APPROVE", revision=1).status_code == 409
    stale_edit = analyst.post(f"{path}/edit", data={**OFFER_DRAFT, "revision": 1})
    assert stale_edit.status_code == 409
    assert action(manager, path, "REQUEST_REVIEW", revision=2).status_code == 303
    assert action(approver, path, "REJECT", revision=2, note="Clarify the replenishment message").status_code == 303
    assert "Clarify the replenishment message" in viewer.get(path).text
    with connect(url) as db:
        assert campaign_version(db, cid, 1) == before
    try:
        with connect(url) as db:
            db.execute("UPDATE ml_campaign_versions SET content = '{}' WHERE campaign_id = %s AND revision = 1", (cid,))
    except RaiseException as error:
        assert "immutable" in str(error)
    else:
        raise AssertionError("A saved revision could be overwritten.")
    print("Builder: exact catalog terms and audience reasons displayed. Manager requests and schedules. Approver approves or returns. Editing kept revision 1 intact and reopened review for revision 2.")

    other = create(analyst, {**OFFER_DRAFT, "name": "Second Beauty campaign"})
    assert action(manager, other, "REQUEST_REVIEW").status_code == 303
    response = action(approver, other, "APPROVE")
    assert response.status_code == 409 and "after other campaign approvals" in response.text
    no_offer = create(manager, {**OFFER_DRAFT, "name": "No-offer test", "offer_id": "", "budget": "", "group_id": "group_1"})
    assert "No offer selected." in viewer.get(no_offer).text
    assert action(manager, no_offer, "REQUEST_REVIEW").status_code == 303
    assert action(approver, no_offer, "APPROVE").status_code == 303
    print("Offers: invalid terms and unsupported claims are rejected. A second approval cannot exceed the shared budget. A separate no-offer campaign can be approved.")


def check_changed_source(url, clients, path):
    _, analyst, manager, approver = [clients[role] for role in ROLES]
    campaign = create(analyst, {**OFFER_DRAFT, "name": "Eligibility check", "offer_id": "", "budget": ""})
    assert action(manager, campaign, "REQUEST_REVIEW").status_code == 303
    cid = UUID(campaign.rsplit("/", 1)[1])
    with connect(url) as db:
        row = campaign_version(db, cid)
    eligible = next(r for r in row["actions"]["REQUEST_REVIEW"]["detail"]["audience"]["members"] if not r["reasons"])
    with closing(sqlite3.connect(path)) as lab, lab:
        lab.execute("UPDATE channel_consents SET status='OPTED_OUT' WHERE customer_id=? AND channel='EMAIL'",
                    (eligible["customer_id"],))
    with patch("campaign_builder.SOURCE", path):
        blocked = action(approver, campaign, "APPROVE")
    assert blocked.status_code == 409 and "Eligibility changed" in blocked.text
    with connect(url) as db:
        assert campaign_state(campaign_version(db, cid)) == "Awaiting approval"
    offered = create(analyst, {**OFFER_DRAFT, "name": "Offer change check"})
    assert action(manager, offered, "REQUEST_REVIEW").status_code == 303
    with closing(sqlite3.connect(path)) as lab, lab:
        lab.execute("UPDATE offer_catalog SET discount_pct = 0.2 WHERE offer_id = 'OF01-D10'")
    with patch("campaign_builder.SOURCE", path):
        blocked = action(approver, offered, "APPROVE")
    assert blocked.status_code == 409 and "saved audience or offer changed" in blocked.text
    print("Review: changed consent and changed catalog terms each stopped approval on the copied student data.")


def live_state(url):
    with connect(url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        return status(db), classroom_state(db)


def main():
    url = database_url()
    before = live_state(url)
    assert before[0]["status"] == "HOLD" and before[1]["classmate_sends"] == 0
    with TemporaryDirectory(prefix="marketlane-campaign-check-") as directory, fixture_database(url) as fixture:
        source = Path(directory) / "source.db"
        shutil.copyfile(SOURCE, source)
        app = create_app(fixture, legacy=Path(directory) / "absent.sqlite3",
                         classroom_scopes={"classmates": fixture, "rehearsal": fixture})
        with TestClient(app, base_url=ORIGIN, headers=HEADERS, follow_redirects=False) as guest:
            with connect(fixture) as db:
                for role in ROLES:
                    create_account(db, role.lower(), role, PASSWORD)
            clients = {role: login(app, role) for role in ROLES}
            try:
                check_permissions(app, fixture, guest, clients)
                check_builder(fixture, clients)
                check_changed_source(fixture, clients, source)
            finally:
                for client in clients.values():
                    client.close()
    assert live_state(url) == before
    print("Saved rollout and personal rehearsal unchanged. No classmate sends or external provider calls.")


if __name__ == "__main__":
    main()
