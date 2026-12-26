"""Verify campaign questions against saved rows, with optional live model calls."""

import argparse
import json
import re
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from ai_provider import Completion, ProviderError
from campaign_question_tools import QuestionScope, choices, select_campaigns
from dashboard import create_app
from draft_store import connect, database_url
from marketing_questions import read_postgres
from register_experiment import EXPERIMENT_ID
from simulate_experiment import BASELINE_RUN
from staff import create_account
from verify_campaign_builder import HEADERS, ORIGIN, PASSWORD, login
from verify_historical_simulator import GROUP3, saved_state
from verify_scenario_fixtures import fixture_database


PATH = "/questions/campaigns"
VIEWER = {"username": "fixture-viewer", "role": "VIEWER"}
QUESTION = "Why did variant B stay on hold in both experiments?"
ORIGINAL_PAIR = {"campaign": EXPERIMENT_ID, "compare_to": GROUP3}


def request_plan(tool, metric, arm="", scopes=("c1", "c2"), comparison=""):
    return {"lookups": [dict(campaign=ref, tool=tool, metric=metric, arm=arm) for ref in scopes],
            "comparison": comparison}


class ScriptedProvider:
    def __init__(self, plan, writing=None):
        self.plan, self.writing = plan, writing
        self.calls = []

    def complete_json(self, messages, schema):
        payload = json.loads(messages[1]["content"])
        self.calls.append(payload)
        data = self.plan
        if "paragraphs" in schema["properties"]:
            if self.writing == "outage":
                raise ProviderError("Controlled outage")
            data = self.writing or {"paragraphs": [f"[[{key}]]." for key in payload["checked_claims"]]}
        return Completion(data, "fixture", "staff-questions", "fixture", 0, 0, 1)


def test_client(url, provider=None, *, meter=False):
    app = create_app(url, provider=provider, meter_models=meter)
    app.state.database_url = url
    return TestClient(app, base_url=ORIGIN, headers=HEADERS, follow_redirects=False)


def stored_rows(url):
    with read_postgres(url) as db:
        campaigns = choices(db)
        assert db.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"] == "on"
        stats = db.execute("""
            SELECT r.experiment_id, r.run_id, a.report->'arm_metrics'->'B' AS b,
                   a.report->'arm_metrics'->'CONTROL' AS control
            FROM ml_experiment_evaluations a JOIN ml_simulation_runs r USING (run_id)
            WHERE r.experiment_id = ANY(%s) AND a.report->>'rollout_status' = 'HOLD'
        """, ([EXPERIMENT_ID, GROUP3],)).fetchall()
        reports = {row["experiment_id"]: row for row in stats}
        assert set(reports) == {EXPERIMENT_ID, GROUP3}
        demo = next(row for row in campaigns if row.demo)
        delivery = db.execute("""
            SELECT count(*) FILTER (WHERE j.state = 'QUEUED') AS queued,
                   count(*) FILTER (WHERE j.state = 'RESERVED') AS reserved,
                   count(*) FILTER (WHERE j.state = 'BLOCKED') AS blocked,
                   (SELECT count(*) FROM ml_rollout_receipts r WHERE r.request_key IN (
                       SELECT request_key FROM ml_rollout_jobs WHERE experiment_id = %s)) AS attempted
            FROM ml_rollout_jobs j WHERE j.experiment_id = %s
        """, (demo.experiment_id, demo.experiment_id)).fetchone()
    return campaigns, reports, demo, delivery


def check_role_gate(url):
    with TemporaryDirectory(prefix="marketlane-question-gate-") as directory, fixture_database(url) as fixture:
        app = create_app(fixture, legacy=Path(directory) / "absent.sqlite3", meter_models=False,
                         classroom_scopes={"classmates": fixture, "rehearsal": fixture})
        with TestClient(app, base_url=ORIGIN, headers=HEADERS, follow_redirects=False) as guest:
            assert guest.get(PATH).status_code == 303
            assert guest.post(PATH, data={"question": QUESTION}).status_code == 403
            with connect(fixture) as db:
                create_account(db, "viewer", "VIEWER", PASSWORD)
            with login(app, "VIEWER") as viewer:
                assert viewer.get(PATH).status_code == 200
                assert viewer.post(PATH, data={"question": QUESTION}, headers={"Origin": "https://other.invalid"}).status_code == 403
                assert viewer.post(PATH, data={"question": "Send the campaign to the reserve"}).status_code == 403
            with connect(fixture) as db:
                assert db.execute("SELECT 1 FROM ml_authorization_denials WHERE action = 'launch'").fetchone()
    print("Staff session required; cross-origin and launch requests denied.")


def check_answers(url, campaigns, reports, demo, delivery):
    original, less_recent = reports[EXPERIMENT_ID], reports[GROUP3]
    selected = select_campaigns(QUESTION, campaigns, (EXPERIMENT_ID, GROUP3))
    assert [row.experiment_id for row in selected] == [EXPERIMENT_ID, GROUP3]
    if sum(not row.demo for row in campaigns) > 2:
        try:
            select_campaigns(QUESTION, campaigns)
        except QuestionScope as error:
            assert "Choose the two saved experiments" in str(error)
        else:
            raise AssertionError("An unspecified comparison silently picked two out of several experiments.")
    copies = [replace(campaigns[0], aliases=("spring test",)), replace(campaigns[-1], aliases=("spring test",))]
    try:
        select_campaigns("How did spring test do?", copies)
    except QuestionScope as error:
        assert "More than one saved experiment" in str(error)
    else:
        raise AssertionError("An ambiguous campaign name was silently resolved.")
    with patch("campaign_question_routes.actor_for", return_value=VIEWER):
        provider = ScriptedProvider(request_plan("decision", "status", "B"),
                                    {"paragraphs": ["The saved records show that [[F1]], while [[F2]]."]})
        response = test_client(url, provider).post(PATH, data={**ORIGINAL_PAIR, "question": QUESTION, "provider": "groq"})
        assert response.status_code == 200 and response.headers["X-MarketLane-Model-Calls"] == "2", response.text
        assert "Written from checked facts" in response.text and "The saved records show that" in response.text
        assert 'marketlane_question_provider=groq' in response.headers["set-cookie"]
        assert re.findall(r'data-campaign-run="([^"]+)"', response.text) == [original["run_id"], less_recent["run_id"]]
        assert "83 reserve customers on hold" in response.text and "118 reserve customers on hold" in response.text
        assert "0.0299" in response.text and "+4.80" in response.text
        for row in reports.values():
            b, ctl = row["b"], row["control"]
            assert f"{b['retained_buyers']} of {b['assigned']}" in response.text
            assert f"{ctl['retained_buyers']} of {ctl['assigned']}" in response.text
        assert len(provider.calls) == 2 and set(provider.calls[1]) == {"question", "checked_claims"}
        model_input = json.dumps(provider.calls)
        assert original["run_id"] not in model_input and less_recent["run_id"] not in model_input and demo.run_id not in model_input
        assert "Original repeat-buyer experiment" not in model_input and "draft_snapshot" not in model_input

        plan = request_plan("results", "retained", "B", comparison="retained")
        plan["lookups"] += request_plan("simulation_activity", "bounce_rate", "B")["lookups"]
        client = test_client(url, ScriptedProvider(plan))
        result = client.post(PATH, data={**ORIGINAL_PAIR,
                            "question": "Compare variant B’s retained buyers and bounces in both experiments."})
        assert result.status_code == 200 and result.text.count("data-campaign-run=") == 4
        assert "highest recorded retained buyer rate" in result.text

        dated = request_plan("simulation_activity", "attempts", scopes=("c1",))
        client = test_client(url, ScriptedProvider(dated))
        response = client.post(PATH, data={"question": "How many simulated send attempts did the original experiment have on 5 January 2026?"})
        assert "500" in response.text and BASELINE_RUN in response.text
        future = client.post(PATH, data={"question": "How many simulated send attempts did the original experiment have in February 2026?"})
        assert "does not cover the requested dates" in future.text
        reversed_dates = client.post(PATH, data={"question": "How many simulated sends did the original experiment have from 2026-01-10 to 2026-01-05?"})
        assert "chronological order" in reversed_dates.text

        client = test_client(url, ScriptedProvider(request_plan("rollout_delivery", "queue", scopes=("c1",))))
        result = client.post(PATH, data={"question": "Show the queue for the rollout walkthrough."})
        assert demo.run_id in result.text
        for key, label in (("queued", "queued jobs"), ("reserved", "reserved jobs"), ("blocked", "blocked jobs"),
                           ("attempted", "simulated rollout attempts")):
            assert f"{delivery[key]} {label}" in result.text
        receipt_plan = request_plan("rollout_delivery", "delivered", scopes=("c1",))
        receipt = test_client(url, ScriptedProvider(receipt_plan)).post(
            PATH, data={"question": "How many simulated deliveries did the rollout walkthrough record?"},
        )
        assert receipt.status_code == 200 and "Sample receipt keys" in receipt.text and "Simulated rollout deliveries" in receipt.text
        with read_postgres(url) as db:
            keys = db.execute("""
                SELECT r.request_key FROM ml_rollout_receipts r JOIN ml_rollout_jobs j USING (request_key)
                WHERE j.experiment_id = %s AND r.outcome = 'DELIVERED' ORDER BY r.attempted_at, r.request_key LIMIT 3
            """, (demo.experiment_id,)).fetchall()
        assert keys and all(row["request_key"] in receipt.text for row in keys)
        guide = client.post(PATH, data={"campaign": demo.experiment_id, "guide": "bounce_rate"})
        assert "attempts lack a saved delivery outcome" in guide.text
        guide = client.post(PATH, data={"campaign": EXPERIMENT_ID, "compare_to": GROUP3, "guide": "bounce_rate"})
        assert guide.headers["X-MarketLane-Model-Calls"] == "0" and "highest recorded simulated bounce rate" in guide.text

        provider = ScriptedProvider(request_plan("sql", "status", scopes=("c1",)))
        client = test_client(url, provider)
        bad = client.post(PATH, data={"question": "Use a custom SELECT query on the original experiment."})
        assert "lookup or filter is unavailable" in bad.text and "data-campaign-run" not in bad.text
        missing = client.post(PATH, data={"question": "Compare the original experiment with the Diwali campaign."})
        assert "Choose the other saved experiment" in missing.text and missing.headers["X-MarketLane-Model-Calls"] == "0"
        no_real = client.post(PATH, data={"question": "How many real deliveries did the original experiment have?"})
        assert "saved simulated campaign totals" in no_real.text and no_real.headers["X-MarketLane-Model-Calls"] == "0"
        for invalid in ({"paragraphs": ["B will definitely win next month because [[F1]]. [[F2]]."]},
                        {"paragraphs": ["[[F1]], while [[F1]]."]}, "outage"):
            bad_writer = test_client(url, ScriptedProvider(request_plan("decision", "status", "B"), invalid))
            result = bad_writer.post(PATH, data={**ORIGINAL_PAIR, "question": QUESTION})
            assert "Showing the checked facts" in result.text and "Written from checked facts" not in result.text
            assert original["run_id"] in result.text and less_recent["run_id"] in result.text
            assert "definitely win" not in result.text
    print("Compared two decisions, combined two kinds of lookup, filtered by date, and matched rollout queue totals.")
    print("Unknown campaigns, unavailable counts, custom SQL and fabricated/duplicate claims were blocked. Guided and writer fallbacks retained the evidence.")


def verify_live(url, provider, reports):
    with patch("campaign_question_routes.actor_for", return_value=VIEWER):
        response = test_client(url, meter=True).post(PATH, data={**ORIGINAL_PAIR, "question": QUESTION, "provider": provider})
    success = (response.status_code == 200 and response.headers.get("X-MarketLane-Model-Calls") == "2"
               and "Written from checked facts" in response.text and all(row["run_id"] in response.text for row in reports.values())
               and "0.0299" in response.text and "4.80" in response.text)
    if not success:
        feedback = re.findall(r'<p class="helper" role="status">([^<]*)', response.text)
        raise AssertionError((provider, response.status_code, response.headers.get("X-MarketLane-Model-Calls"), feedback))
    print(f"Live {provider}: two model calls, checked natural-language answer, and both saved run IDs.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", choices=("groq", "codex"))
    args = parser.parse_args()
    url = database_url()
    before = saved_state(url)
    assert before[2]["status"] == "HOLD" and before[3]["classmate_sends"] == 0
    campaigns, reports, demo, delivery = stored_rows(url)
    check_role_gate(url)
    check_answers(url, campaigns, reports, demo, delivery)
    try:
        if args.live:
            verify_live(url, args.live, reports)
    finally:
        assert saved_state(url) == before
        assert stored_rows(url)[3] == delivery
    print("Both official holds, the demo queue, and classroom records stayed unchanged.")


if __name__ == "__main__":
    main()
