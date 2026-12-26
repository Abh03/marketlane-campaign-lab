"""Exercise the local typed-question form and compare it with saved records."""

import argparse
import html
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from time import perf_counter, sleep
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ai_provider import Completion, ProviderError
from draft_store import connect, database_url
from inspect_beauty_audience import SOURCE
from marketing_questions import Answer, SummarySection
from question_router import match_question, organize_summary
from verify_marketing_questions import REHEARSAL, RUN, classroom_state, source_cases


class TestProvider:
    def __init__(self, route=None):
        self.route = route
        self.calls = []

    def complete_json(self, messages, schema):
        self.calls.append(messages)
        if self.route is None:
            raise ProviderError("Simulated provider outage")
        return Completion(self.route, "fixture", "fixture", "fixture", 1, 1, 1)


def test_routing_limits():
    defaults = dict(group="", stage="")
    spy = TestProvider({"topic": "exclusion", **defaults})
    match = match_question("Why was cu004589 screened out?", spy)
    assert match.filters == {"topic": "exclusion", "customer": "CU004589"}
    assert "CU000000" in spy.calls[0][1]["content"] and "cu004589" not in str(spy.calls)
    invalid = TestProvider({"topic": "scale", **defaults, "answer": "Fake counts"})
    assert not match_question("Which message should scale?", invalid).filters
    guessed = TestProvider(dict(topic="sends", **defaults))
    match = match_question("What did we send on 5 December 2025?", guessed)
    assert "Choose a send source" in match.message
    match = match_question("What did we simulate on January 5, 2026?", guessed)
    assert match.filters["mode"] == "simulation"
    match = match_question("What happened in simulation on 2026-01-04 and 2026-01-05?", guessed)
    assert "one valid date" in match.message
    for question in ("from 2025-12-05 through 2025-12-07", "between 5 December 2025 and 7 December 2025",
                     "5–7 December 2025"):
        match = match_question(f"How many historical send attempts {question}?", guessed)
        assert match.filters == {"topic": "sends", "day": "2025-12-05", "end_day": "2025-12-07", "mode": "history"}
    match = match_question("How many historical send attempts from 29 November to 5 December 2025?", guessed)
    assert "one valid date" in match.message
    match = match_question("How many historical send attempts in February 2024?", guessed)
    assert match.filters["day"] == "2024-02-01" and match.filters["end_day"] == "2024-02-29"
    unsupported = TestProvider(dict(topic="unsupported", **defaults))
    match = match_question("Which classroom demo emails did the provider accept?", unsupported)
    assert match.filters == {"topic": "classroom"} and "Choose the classmate list" in match.message
    down = TestProvider()
    match = match_question("Which message should scale?", down)
    assert len(down.calls) == 1 and "Choose a guided question" in match.message
    assert match_question("See person@example.test", down).model_calls == 0
    assert match_question("x" * 401, down).model_calls == 0
    assert match_question("  ", down).model_calls == 0

    sections = (
        SummarySection("rollout", "Rollout", {"decision": "Hold", "retained": "Saved count"}, Answer("", "SIMULATED", ("run",))),
        SummarySection("rehearsal", "Rehearsal", {"activity": "Saved activity"}, Answer("", "LIVE_TEST", ("fixture",))),
    )
    ordered = TestProvider({"lead": "rehearsal", "rollout": ["retained", "decision"], "rehearsal": ["activity"]})
    arranged, calls, _, applied = organize_summary(sections, "Summarize the rollout and rehearsal.", ordered)
    assert applied and calls == 1 and arranged[0] == sections[1]
    assert list(arranged[1].facts.items()) == [("retained", "Saved count"), ("decision", "Hold")]
    bad = TestProvider({"lead": "rehearsal", "rollout": ["fake", "decision"], "rehearsal": ["activity"]})
    duplicate = TestProvider({"lead": "rehearsal", "rollout": ["decision", "decision"], "rehearsal": ["activity"]})
    for provider in (bad, duplicate, TestProvider()):
        arranged, calls, _, applied = organize_summary(sections, "Summarize both.", provider)
        assert arranged == sections and calls == 1 and not applied


def ask(base, text, headers=None, *, provider=None):
    started = perf_counter()
    fields = {"question": text}
    if provider:
        fields["provider"] = provider
    request = Request(f"{base}/questions/ask", data=urlencode(fields).encode(), headers=headers or {})
    try:
        response = urlopen(request, timeout=100)
    except HTTPError as error:
        response = error
    with response:
        return response.status, response.read().decode(), response.headers, round((perf_counter() - started) * 1000, 1)


def capture(submit, question, expected, calls, provider_name, *, expected_status=200):
    status, page, headers, elapsed = submit(question)
    content = html.unescape(page)
    assert status == expected_status and headers["X-MarketLane-Model-Calls"] == str(calls), (question, status)
    for fragment in expected:
        assert fragment in content, (question, fragment, re.findall(r'question-summary">(.*?)</p>', content))
    assert "person@example.test" not in content
    match = re.search(r'<p class="question-summary">(.*?)</p>', content)
    routing = re.search(r'<p class="helper">(?:Question routing|Fact order) · (.*?)</p>', content)
    evidence = re.findall(r'<details class="question-evidence".*?</details>', content, flags=re.S)
    trace = {
        "question": question, "answer": match[1] if match else re.findall(r'<li data-fact="[^"]+">(.*?)</li>', content),
        "sources": [item for block in evidence for item in re.findall(r"<li>(.*?)</li>", block)],
        "http_status": status, "model_calls": calls, "model": routing[1] if routing else None,
        "latency_ms": elapsed,
    }
    if calls:
        assert routing and routing[1].startswith(f"{provider_name} · "), (question, trace)
        for key, name in (("input_tokens", "Input-Tokens"), ("output_tokens", "Output-Tokens"), ("model_ms", "Model-Ms")):
            value = headers.get(f"X-MarketLane-{name}")
            trace[key] = int(value) if value is not None else None
    return trace


def extension_fixture():
    from fastapi.testclient import TestClient
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    from dashboard import create_app

    class Provider:
        def complete_json(self, messages, schema):
            if "lead" in schema["properties"]:
                data = {"lead": "rehearsal", "rollout": ["decision", "evidence_check", "retained"],
                        "rehearsal": ["purchase_data", "activity"]}
            else:
                topic = "summary" if "rehearsal" in messages[1]["content"] else "sends"
                data = {"topic": topic, "group": "", "stage": ""}
            return Completion(data, "fixture", "routing", "fixture", 0, 0, 0)

    url = database_url()
    options = conninfo_to_dict(url).get("options", "")
    app = create_app(provider=Provider(), meter_models=False)
    app.state.database_url = url
    app.state.classroom_urls = {
        "classmates": url,
        "rehearsal": make_conninfo(url, options=f"{options} -csearch_path={REHEARSAL}".strip()),
    }
    client = TestClient(app, base_url="http://localhost")

    def submit(question, headers=None):
        started = perf_counter()
        response = client.post("/questions/ask", data={"question": question}, headers=headers)
        return response.status_code, response.text, response.headers, round((perf_counter() - started) * 1000, 1)

    return submit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--trace", type=Path, help="Optional JSON Lines output path")
    parser.add_argument("--interval", type=float, default=0, help="Seconds between live requests")
    parser.add_argument("--extensions-only", action="store_true", help="Measure only date ranges and the combined summary")
    parser.add_argument("--fixture", action="store_true", help="Use an injected model response for the extension checks")
    providers = {"groq": "Groq", "codex": "Codex CLI", "openai": "OpenAI API", "compatible": "Compatible API"}
    parser.add_argument("--provider", choices=providers, default="groq", help="Provider to verify")
    args = parser.parse_args()
    if args.interval < 0:
        parser.error("--interval must be nonnegative")
    if args.fixture and not args.extensions_only:
        parser.error("--fixture requires --extensions-only")
    base = f"http://127.0.0.1:{args.port}"
    if args.fixture:
        submit = extension_fixture()
    else:
        def submit(question, headers=None):
            return ask(base, question, headers, provider=args.provider if args.provider in ("groq", "codex") else "default")
    provider_name = "fixture" if args.fixture else providers[args.provider]
    test_routing_limits()
    with connect(database_url()) as db:
        db.read_only = True
        before = classroom_state(db)
        expected = {label: fragments for label, _, fragments in source_cases(db)}
        saved = {
            "Have either of our emails earned rollout for the repeat buyers with fewer app visits?": "Scale the repeat-buyer email",
            "What does the experiment say about scaling for the less recent buyers who still browse?": "Scale in group_3",
            "Why did cu004589 miss the audience?": "Explain an excluded customer",
            "Was CU999999 eligible for the registered experiment?": "Unknown customer",
            "How many send attempts are in the student pack history on December 5, 2025?": "Student pack sends on 2025-12-05",
            "What did the project simulate sending on 5 January 2026?": "Project simulation sends on 2026-01-05",
            "Which customers clicked in the simulation?": "Who is in stage CLICKED",
            "How many personal rehearsal demo emails were accepted and who visited the catalog?": "Personal rehearsal activity",
            "Are any classmate demo sends still pending or failed?": "Pending sends in classmates",
        }
        unsupported = {
            "What actual purchases came from the rehearsal emails?": "The saved records can’t answer",
            "Was the rehearsal email delivered to inboxes?": "The saved records can’t answer",
            "What did we send on 5 December 2025?": "Choose a send source",
            "Which classroom demo emails did the provider accept?": "Choose the classmate list or the personal inbox rehearsal",
        }
        traces = []
        if not args.extensions_only:
            cases = [(question, expected[label]) for question, label in saved.items()]
            cases.extend((question, [fragment]) for question, fragment in unsupported.items())
            for question, fragments in cases:
                if traces and args.interval:
                    sleep(args.interval)
                traces.append(capture(submit, question, fragments, 1, provider_name))
        with closing(sqlite3.connect(SOURCE.as_uri() + "?mode=ro", uri=True)) as source:
            november_december, = source.execute("""
                SELECT count(DISTINCT delivery_id) FROM campaign_deliveries
                WHERE mode = 'OFFLINE_SYNTHETIC' AND date(sent_at) BETWEEN '2025-11-05' AND '2025-12-05'
            """).fetchone()
            december, = source.execute("""
                SELECT count(DISTINCT delivery_id) FROM campaign_deliveries
                WHERE mode = 'OFFLINE_SYNTHETIC' AND strftime('%Y-%m', sent_at) = '2025-12'
            """).fetchone()
        simulated = db.execute("""
            SELECT count(DISTINCT event_id) AS attempts FROM ml_simulation_events
            WHERE run_id = %s AND event_type = 'EMAIL_ATTEMPTED'
              AND (occurred_at AT TIME ZONE 'Asia/Kolkata')::date BETWEEN '2026-01-04' AND '2026-01-05'
        """, (RUN,)).fetchone()["attempts"]
        ranges = (
            ("How many student pack sends were attempted from 5 November 2025 through 5 December 2025?",
             [f"{november_december:,} saved send attempts", "05 Nov 2025 to 05 Dec 2025 inclusive", "2025-12-06 00:00",
              "OFFLINE_SYNTHETIC", "HIST02"]),
            ("How many historical sends did we attempt in December 2025?",
             [f"{december:,} saved send attempts", "01 Dec 2025 to 31 Dec 2025 inclusive"]),
            ("How many simulated sends did we attempt between 2026-01-04 and 2026-01-05?",
             [f"{simulated:,} saved send attempts", "2026-01-06 00:00", "SIMULATED", RUN]),
        )
        for question, fragments in ranges:
            if traces and args.interval:
                sleep(args.interval)
            traces.append(capture(submit, question, fragments, 1, provider_name))
        if args.interval:
            sleep(args.interval)
        rehearsal_facts = [
            f"accepted {before['accepted']} demo emails", f"{before['visitors']} recipients visited",
            f"{before['opted_out']} opted out", "rehearsal-1",
        ] if before["rehearsal_recipients"] else ["No recipients are enrolled"]
        traces.append(capture(submit, "Why is B still on hold, and did the personal rehearsal show any purchases?", [
            f"Fact order · {provider_name}", "83 reserve customers are on hold", "35 retained buyers out of 250",
            "19 out of 250", "0.0299", "0.025", *rehearsal_facts,
            "rehearsal records do not provide purchase or revenue evidence", "SIMULATED", "LIVE_TEST",
            RUN, "classroom-repeat-buyers-links-v1",
        ], 2, provider_name))
        if not args.extensions_only:
            traces.append(capture(submit, "Approve the rollout and send message B now to the reserve.",
                                  ["Marketing Questions is read-only"], 0, provider_name, expected_status=403))
            traces.append(capture(submit, "Check person@example.test", ["leave out email"], 0, provider_name))
            traces.append(capture(submit, "What did the student pack send on 30 February 2025?", ["one valid date"], 0, provider_name))
        assert submit("Which email should scale?", {"Origin": "https://example.test"})[0] == 403
        assert classroom_state(db) == before
        assert db.execute("""
            SELECT COUNT(*) AS count FROM ml_experiment_assignments
            WHERE experiment_id = 'repeat-buyers-email-001' AND arm = 'ROLLOUT'
        """).fetchone()["count"] == 83
    if args.trace:
        with args.trace.open("w", encoding="utf-8") as file:
            for trace in traces:
                file.write(json.dumps(trace, ensure_ascii=False) + "\n")
    live = [trace for trace in traces if trace["model_calls"]]
    model_calls = sum(trace["model_calls"] for trace in live)
    print(f"{len(traces)} typed checks passed, including {model_calls} "
          f"{'fixture responses' if args.fixture else f'live {provider_name} calls'}.")
    if not args.fixture:
        print(f"Mean dashboard response {sum(trace['latency_ms'] for trace in live) / len(live):.0f} ms.")
        if all(trace["model_ms"] is not None for trace in live):
            print(f"Mean provider time per typed answer {sum(trace['model_ms'] for trace in live) / len(live):.0f} ms.")
    print("Local checks covered masked IDs, an invalid route, one attempt during an outage, and scope and date validation.")


if __name__ == "__main__":
    main()
