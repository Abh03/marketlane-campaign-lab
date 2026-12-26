"""Export reviewed synthetic results, timings, and redacted integration summaries."""

import argparse
import csv
import json
import statistics
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from time import perf_counter
from unittest.mock import patch


def write_csv(path, fields, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def encode(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(type(value).__name__)


def write_json(path, data):
    path.write_text(json.dumps(data, default=encode, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def trace_row(row, kind, number):
    # Stored test prompts and results use the synthetic scenario and redacted rehearsal counts.
    keys = ("question", "inputs", "answer", "sources", "latency_ms", "http_status", "model_calls",
            "input_tokens", "output_tokens", "model", "model_ms")
    return {"trace_id": f"{kind}-{number:02}", "mode": kind,
            **{key: row[key] for key in keys if key in row}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True, help="Working copy with verified saved records.")
    parser.add_argument("--check-hosted", action="store_true", help="Query the existing verified Supabase campaign read-only.")
    args = parser.parse_args()
    source = args.source_root.resolve()
    target = Path(__file__).resolve().parents[1] / "evidence"
    receipt_dir = target / "live_integration_receipts"
    receipt_dir.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(source / "codebase" / "campaigns"))

    from draft_store import connect, database_url
    from evaluate_experiment import evaluate_outcomes
    from hosted_dashboard import SCHEMA, SCHEMA_ENV, hosted_url
    from marketing_questions import read_postgres
    from simulate_experiment import SEED, build_run
    from verify_dashboard_rollout import held_state
    from verify_marketing_questions import capture, source_cases

    url = database_url()
    before = held_state(url)
    plans, results, timings = {}, [], []
    for key, saved in before[0].items():
        experiment, assignments, _, report, _, _ = saved
        plan = dict(experiment["plan"])
        plans[key] = {"run_id": report["run_id"], "plan": plan,
                      "approved_message_copy": experiment["draft_snapshot"]["variants"]}
        for arm, metrics in report["arm_metrics"].items():
            comparison = report["comparisons_vs_control"].get(arm, {})
            lower, upper = comparison.get("newcombe_interval_percentage_points", (None, None))
            results.append({"mode": report["mode"], "experiment_id": key, "run_id": report["run_id"],
                            "arm": arm, "assigned": metrics["assigned"], "retained_buyers": metrics["retained_buyers"],
                            "retained_rate": metrics["retained_rate"], "lift_pp": comparison.get("retained_lift_percentage_points"),
                            "ci_low_pp": lower, "ci_high_pp": upper, "confidence_level": comparison.get("confidence_level"),
                            "p_value": comparison.get("p_value"), "margin_per_assigned_inr": metrics["contribution_per_assigned_inr"],
                            "opt_out_customers": metrics["opt_out_customers"], "decision": comparison.get("decision", "BASELINE"),
                            "failed_checks": ", ".join(comparison.get("failed_checks", [])),
                            "rollout": report["rollout_status"], "reserve": report["rollout_reserve"],
                            "lab_start": plan["eligible_as_of"], "purchase_window_end": plan["purchase_window_end_exclusive"],
                            "refund_maturity": plan["refund_maturity_end_exclusive"]})
        seconds = []
        for _ in range(3):
            start = perf_counter()
            _, _, _, profiles, events = build_run(experiment, assignments, plan.get("simulation_seed", SEED))
            evaluation = evaluate_outcomes(plan, assignments, events)
            seconds.append(round(perf_counter() - start, 4))
            assert evaluation["arm_metrics"] == report["arm_metrics"]
        timings.append({"experiment_id": key, "customers_per_run": len(profiles), "runs_s": seconds,
                        "median_s": statistics.median(seconds)})
    write_json(target / "frozen_plans.json", plans)
    write_csv(target / "experiment_results.csv", list(results[0]), results)

    with read_postgres(url) as db:
        cases = list(source_cases(db))
        attempts = db.execute("""
            SELECT id, provider, model, started_at, status, input_tokens, output_tokens, latency_ms, gross_estimate_usd
            FROM ml_model_attempts ORDER BY id
        """).fetchall()
        rehearsal = db.execute("""
            SELECT d.provider_name, d.attempted_at, d.accepted_at, d.status,
                   r.consented_at, r.opted_out_at,
                   count(*) FILTER (WHERE l.action = 'catalog' AND l.used_at IS NOT NULL) AS catalog_actions
            FROM marketlane_classroom_link_rehearsal.ml_classroom_deliveries d
            JOIN marketlane_classroom_link_rehearsal.ml_classroom_recipients r USING (alias)
            LEFT JOIN marketlane_classroom_link_rehearsal.ml_classroom_links l
              ON l.alias = d.alias AND l.fixture_id = d.fixture_id
            GROUP BY d.alias, d.provider_name, d.attempted_at, d.accepted_at, d.status, r.consented_at, r.opted_out_at
            ORDER BY d.accepted_at, d.alias
        """).fetchall()
    guided = capture("http://127.0.0.1:8765", cases)
    trace = [trace_row(row, "guided-local", index) for index, row in enumerate(guided, 1)]
    runtime = source / "codebase" / "campaigns" / "runtime"
    observed_traces = []
    for file, label in (("phase8-codex-provider-traces.jsonl", "live-codex"),
                        ("phase8-typed-question-traces.jsonl", "live-groq"),
                        ("phase8-range-summary-fixture-traces.jsonl", "fixture-model")):
        if (runtime / file).is_file():
            saved = [json.loads(line) for line in (runtime / file).read_text(encoding="utf-8-sig").splitlines()]
            selected = [trace_row(row, label, index) for index, row in enumerate(saved, 1)]
            trace.extend(selected)
            if label.startswith("live-"):
                observed_traces.extend(selected)
    usage_rows = []
    for row in attempts:
        trace_id = f"ledger-{row['id']}"
        trace.append({"trace_id": trace_id, "mode": "observed-provider-ledger", "provider": row["provider"],
                      "model": row["model"], "started_at": row["started_at"], "status": row["status"],
                      "latency_ms": row["latency_ms"], "input_tokens": row["input_tokens"], "output_tokens": row["output_tokens"]})
        usage_rows.append(dict(run_id="", purpose="Provider attempt in local dashboard ledger",
                               timestamp=row["started_at"].isoformat(), mode="observed-provider-ledger",
                               provider=row["provider"], model=row["model"], input_tokens=row["input_tokens"],
                               output_tokens=row["output_tokens"], cached_tokens="", calls=1,
                               latency_ms=row["latency_ms"], status=row["status"], currency="USD",
                               gross_cost=row["gross_estimate_usd"], cash_cost="", trace_id=trace_id))
    for row in observed_traces:
        usage_rows.append(dict(run_id="", purpose=row["question"], timestamp="", mode="observed-question-trace",
                               provider=row["mode"].removeprefix("live-"), model=row.get("model", ""),
                               input_tokens=row.get("input_tokens"), output_tokens=row.get("output_tokens"), cached_tokens="",
                               calls=row.get("model_calls"), latency_ms=row.get("latency_ms"), status=row.get("http_status"),
                               currency="USD", gross_cost="", cash_cost="", trace_id=row["trace_id"]))
    write_csv(target / "model_usage.csv", list(usage_rows[0]), usage_rows)
    (target / "trace.jsonl").write_text("".join(json.dumps(row, default=encode, ensure_ascii=False) + "\n" for row in trace),
                                        encoding="utf-8")
    write_json(target / "benchmark_measurements.json", {
        "captured_on": date.today().isoformat(), "simulation_replay": timings,
        "guided_questions": len(guided), "guided_latency_ms": {"mean": round(statistics.mean(row["latency_ms"] for row in guided), 2),
        "median": round(statistics.median(row["latency_ms"] for row in guided), 2),
        "min": min(row["latency_ms"] for row in guided), "max": max(row["latency_ms"] for row in guided)},
        "live_peer_sends_in_this_measurement": 0, "trace_count": len(trace)})
    write_json(receipt_dir / "classroom_aggregate.json", {"mode": "LIVE_TEST", "source": "saved local classroom records",
               "personal_rehearsal": {key: before[3][key] for key in ("accepted", "visitors", "opted_out")},
               "classmate_demo": {key: before[3][key] for key in ("classmates", "approvals", "classmate_sends")},
               "classmate_demo_status": "DEFERRED"})
    write_json(receipt_dir / "personal_rehearsal_receipts.json", {"mode": "LIVE_TEST_PERSONAL",
               "receipts": [{"rehearsal_record": f"R{number}", **row} for number, row in enumerate(rehearsal, 1)]})
    if args.check_hosted:
        with patch.dict("os.environ", {SCHEMA_ENV: SCHEMA}), read_postgres(hosted_url()) as db:
            hosted = db.execute("""
                SELECT current_schema() AS schema,
                    (SELECT count(*) FROM ml_campaign_versions WHERE campaign_id = %s) AS saved_campaign_revisions,
                    (SELECT count(*) FROM ml_staff_audit WHERE campaign_id = %s AND role = 'VIEWER'
                     AND action = 'SAVE_CAMPAIGN' AND outcome = 'DENIED') AS saved_viewer_denials,
                    (SELECT count(*) FROM ml_classroom_recipients) AS classroom_recipients,
                    (SELECT count(*) FROM ml_classroom_deliveries) AS classroom_deliveries
            """, ("43b6caaa-144b-486a-9b2c-f031ff811607",) * 2).fetchone()
        assert hosted["schema"] == SCHEMA and hosted["saved_campaign_revisions"] == hosted["saved_viewer_denials"] == 1
        assert hosted["classroom_recipients"] == hosted["classroom_deliveries"] == 0
        write_json(receipt_dir / "supabase_readback.json", {"checked_on": date.today().isoformat(), "mode": "SIMULATED", **hosted})
    assert held_state(url) == before
    print(f"Exported {len(results)} arm results, {len(trace)} trace rows, and {len(usage_rows)} usage rows. Both holds and classroom counts matched.")


if __name__ == "__main__":
    main()
