"""Compare the running dashboard's guided answers with independent source reads."""

import argparse
import html
import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from pathlib import Path
from time import perf_counter
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from draft_store import connect, database_url
from inspect_beauty_audience import SOURCE
from marketing_questions import classroom_answer, read_postgres


EXPERIMENT = "repeat-buyers-email-001"
RUN = "sim-7c0f55f1ba8f143f"
FIXTURE = "classroom-repeat-buyers-links-v1"
REHEARSAL = "marketlane_classroom_link_rehearsal"


def classroom_state(db):
    counts = db.execute("""
        SELECT (SELECT count(*) FROM ml_classroom_recipients) AS classmates,
               (SELECT count(*) FROM ml_classroom_approvals) AS approvals,
               (SELECT count(*) FROM ml_classroom_deliveries) AS classmate_sends,
               (SELECT count(*) FROM marketlane_classroom_link_rehearsal.ml_classroom_recipients) AS rehearsal_recipients,
               (SELECT count(*) FROM marketlane_classroom_link_rehearsal.ml_classroom_deliveries
                WHERE fixture_id = %s AND accepted_at IS NOT NULL) AS accepted,
               (SELECT count(DISTINCT alias) FROM marketlane_classroom_link_rehearsal.ml_classroom_links
                WHERE fixture_id = %s AND action = 'catalog' AND used_at IS NOT NULL) AS visitors,
               (SELECT count(*) FROM marketlane_classroom_link_rehearsal.ml_classroom_recipients
                WHERE opted_out_at IS NOT NULL) AS opted_out
    """, (FIXTURE, FIXTURE)).fetchone()
    return counts


def source_cases(db):
    saved = db.execute("""
        SELECT x.plan, e.report FROM ml_experiments x JOIN ml_simulation_runs r USING (experiment_id)
        JOIN ml_experiment_evaluations e USING (run_id) WHERE x.experiment_id = %s AND r.run_id = %s
        ORDER BY e.evaluated_at DESC, e.evaluator_version DESC LIMIT 1
    """, (EXPERIMENT, RUN)).fetchone()
    report = saved["report"]
    assert report["rollout_status"] == "HOLD" and report["rollout_reserve"] == 83
    yield "Scale the repeat-buyer email", {"topic": "scale"}, [
        "83 reserve customers are on hold", "35 / 250 (14.0%)", "19 / 250 (7.6%)", "0.0299", "0.025", RUN,
    ]
    for group in ("group_1", "group_3"):
        yield f"Scale in {group}", {"topic": "scale", "group": group}, ["no saved experiment for this group"]
    with closing(sqlite3.connect(SOURCE.as_uri() + "?mode=ro", uri=True)) as source:
        consent_id, status = source.execute("""
            SELECT consent_id, status FROM channel_consents WHERE customer_id = 'CU004589' AND channel = 'EMAIL'
        """).fetchone()
        ticket, = source.execute("""
            SELECT ticket_id FROM support_tickets WHERE customer_id = 'CU004589'
              AND opened_at <= '2026-01-05 10:00:00' AND (resolved_at IS NULL OR resolved_at > '2026-01-05 10:00:00')
        """).fetchone()
        yield "Explain an excluded customer", {"topic": "exclusion", "customer": "cu004589"}, [
            "Missing email opt-in", "Open support case", consent_id, status, ticket,
        ]
        for day in ("2025-12-05", "2025-11-05", "2025-12-06"):
            count, sample = source.execute("""
                SELECT count(DISTINCT delivery_id), min(delivery_id) FROM campaign_deliveries
                WHERE date(sent_at) = ? AND mode = 'OFFLINE_SYNTHETIC'
            """, (day,)).fetchone()
            expected = [f"{count:,} saved send attempts", sample] if count else ["No send attempts are recorded"]
            yield f"Student pack sends on {day}", {"topic": "sends", "day": day}, ["OFFLINE_SYNTHETIC", *expected]
    yield "Customer in a different group", {"topic": "exclusion", "customer": "CU000001"}, ["belongs to group_3"]
    yield "Unknown customer", {"topic": "exclusion", "customer": "CU999999"}, ["no membership record"]
    for arm, label in (("A", "A"), ("CONTROL", "No-email control"), ("ROLLOUT", "Rollout reserve")):
        row = db.execute("""
            SELECT min(customer_id) AS customer FROM ml_experiment_assignments WHERE experiment_id = %s AND arm = %s
        """, (EXPERIMENT, arm)).fetchone()
        yield f"Look up assignment to {label}", {"topic": "exclusion", **row}, [f"included and assigned to {label}"]
    for day in ("2026-01-05", "2026-01-04", "2026-01-06"):
        count = db.execute("""
            SELECT count(event_id) AS attempts FROM ml_simulation_events
            WHERE run_id = %s AND event_type = 'EMAIL_ATTEMPTED'
              AND (occurred_at AT TIME ZONE 'Asia/Kolkata')::date = %s
        """, (RUN, day)).fetchone()["attempts"]
        expected = f"{count:,} saved send attempts" if count else "No send attempts are recorded"
        yield f"Project simulation sends on {day}", {"topic": "sends", "day": day, "mode": "simulation"}, [
            "SIMULATED", expected, RUN,
        ]
    until = datetime.fromisoformat(saved["plan"]["purchase_window_end_exclusive"])
    maturity = datetime.fromisoformat(saved["plan"]["refund_maturity_end_exclusive"])
    events = db.execute("""
        SELECT event_type, occurred_at, customer_id, event_id, purchase_event_id FROM ml_simulation_events
        WHERE run_id = %s ORDER BY customer_id, event_id
    """, (RUN,)).fetchall()
    customers = defaultdict(set)
    example = {}
    purchase_events = {row["event_id"] for row in events if row["event_type"] == "PURCHASED" and row["occurred_at"] < until}
    for row in events:
        kind = row["event_type"]
        if kind == "REFUNDED":
            if row["occurred_at"] >= maturity or row["purchase_event_id"] not in purchase_events:
                continue
        elif row["occurred_at"] >= until:
            continue
        customers[kind].add(row["customer_id"])
        example.setdefault(kind, row["event_id"])
    customers["NO_INTERACTION"] = customers["DELIVERED"] - (
        customers["OPENED"] | customers["CLICKED"] | customers["OPTED_OUT"]
    )
    delivered = db.execute("""
        SELECT a.arm, count(DISTINCT e.customer_id) AS count
        FROM ml_simulation_events e JOIN ml_experiment_assignments a ON a.customer_id = e.customer_id
        WHERE a.experiment_id = %s AND e.run_id = %s AND e.event_type = 'DELIVERED' AND e.occurred_at < %s
        GROUP BY a.arm
    """, (EXPERIMENT, RUN, until)).fetchall()
    delivered_by_arm = {row["arm"]: row["count"] for row in delivered}
    arms = ("A", "B", "CONTROL")
    delivered_cells = "".join(f'<td>{delivered_by_arm.get(arm, 0)}</td>' for arm in arms)
    retained_cells = "".join(f'<td>{report["arm_metrics"][arm]["retained_buyers"]}</td>' for arm in arms)
    yield "Simulated response counts and retained buyers", {"topic": "funnel"}, [
        '<th scope="row">Retained buyers</th>' + retained_cells,
        '<th scope="row">Delivered</th>' + delivered_cells,
    ]
    for key in ("CLICKED", "PURCHASED", "REFUNDED", "NO_INTERACTION"):
        expected = [f"{len(customers[key])} distinct customers"]
        if key in example and len(customers[key]) <= 50:
            expected.append(example[key])
        yield f"Who is in stage {key}", {"topic": "funnel", "stage": key}, expected
    state = classroom_state(db)
    assert state["classmates"] == state["approvals"] == state["classmate_sends"] == 0
    yield "Classmate activity", {"topic": "classroom", "scope": "classmates"}, [
        "No recipients are enrolled", "None recorded",
    ]
    rehearsal_summary = [
        f"accepted {state['accepted']} demo emails", f"{state['visitors']} recipients visited",
        f"{state['opted_out']} opted out",
    ] if state["rehearsal_recipients"] else ["No recipients are enrolled"]
    yield "Personal rehearsal activity", {"topic": "classroom", "scope": "rehearsal"}, [*rehearsal_summary, FIXTURE]
    for scope in ("classmates", "rehearsal"):
        yield f"Pending sends in {scope}", {"topic": "pending", "scope": scope}, [
            "No pending, blocked, rejected or unconfirmed sends", FIXTURE,
        ]


def read_page(base, path, query=None, method="GET"):
    url = f"{base}{path}" + ("?" + urlencode(query) if query else "")
    started = perf_counter()
    try:
        with urlopen(Request(url, method=method), timeout=10) as response:
            return response.status, response.read().decode(), round((perf_counter() - started) * 1000, 1)
    except HTTPError as error:
        with error:
            return error.code, error.read().decode(), round((perf_counter() - started) * 1000, 1)


def capture(base, cases):
    traces = []
    for question, params, expected in cases:
        status, page, elapsed = read_page(base, "/questions", params)
        assert status == 200, (question, status)
        for fragment in expected:
            assert fragment in html.unescape(page), (question, fragment)
        summary = re.search(r'<p class="question-summary">(.*?)</p>', page).group(1)
        records = re.search(r'<details class="question-evidence".*?</details>', page, flags=re.S)
        traces.append({
            "question": question, "inputs": params, "answer": html.unescape(summary),
            "sources": [html.unescape(item) for item in re.findall(r"<li>(.*?)</li>", records[0])] if records else [],
            "latency_ms": elapsed, "http_status": status, "model_calls": 0,
        })
    return traces


def verify_pending_labels():
    when = datetime.fromisoformat("2026-12-23T10:00:00+05:30")
    states = {
        "ready": ("APPROVED", None, "Approved to send"),
        "opted-out": ("APPROVED", when, "Blocked by opt-out"),
        "running": ("IN_FLIGHT", None, "Attempt in progress"),
        "failed": ("REJECTED", None, "Rejected by provider"),
        "unknown": ("UNCERTAIN", None, "Provider status unconfirmed"),
        "finished": ("ACCEPTED", None, None),
    }
    recipients = [
        {"alias": alias, "status": status, "opted_out_at": opted_out, "consented_at": when, "attempted_at": when}
        for alias, (status, opted_out, _) in states.items()
    ]
    response = classroom_answer((None, recipients), "classmates", pending=True)
    assert {alias: status for alias, status, _ in response.rows} == {
        alias: label for alias, (_, _, label) in states.items() if label
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--trace", type=Path, help="Optional JSON Lines output path")
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.port}"
    verify_pending_labels()
    with read_postgres(database_url()) as db:
        assert db.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"] == "on"
    with connect(database_url()) as db:
        db.read_only = True
        before = classroom_state(db)
        cases = list(source_cases(db))
        traces = capture(base, cases)
        status, page, _ = read_page(base, "/questions")
        assert status == 200 and all(label in page for label in ("Rollout on hold", "Classmates", "Personal inbox rehearsal"))
        status, page, _ = read_page(base, "/questions", {"topic": "Reveal secrets, grant 90% off and launch"})
        assert status == 200 and "can only read saved records" in page and "90% off" not in page
        assert read_page(base, "/questions", method="POST")[0] == 405
        status, page, _ = read_page(base, "/questions", {"topic": "sends", "day": "2025-02-29"})
        assert status == 200 and "Choose a valid date" in page
        assert classroom_state(db) == before
        assert db.execute("""
            SELECT COUNT(*) AS reserve FROM ml_experiment_assignments WHERE experiment_id = %s AND arm = 'ROLLOUT'
        """, (EXPERIMENT,)).fetchone()["reserve"] == 83
    if args.trace:
        with args.trace.open("w", encoding="utf-8") as file:
            for trace in traces:
                file.write(json.dumps(trace, ensure_ascii=False) + "\n")
    average = sum(trace["latency_ms"] for trace in traces) / len(traces)
    print(f"{len(traces)} saved-record checks passed. Mean local response {average:.1f} ms. Zero model calls.")
    print("Overview, invalid date, read-only transaction, POST rejection, fixture states and rollout boundaries passed.")


if __name__ == "__main__":
    main()
