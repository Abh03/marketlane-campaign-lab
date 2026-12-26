"""Register or verify the first MarketLane campaign experiment in PostgreSQL."""

import argparse
import csv
import hashlib
import json
import random
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from campaign_overlap import registration_conflict
from draft_store import connect, database_url, initialize, latest_draft, lock_writes
from preview_campaign import DRAFT, read_audience, render_preview


EXPERIMENT_ID = "repeat-buyers-email-001"
PREVIEWED_DRAFT = DRAFT.with_name("repeat_buyers_email.generated-20261221T104314428174Z.json")
COUNTS = {"A": 250, "B": 250, "CONTROL": 250, "ROLLOUT": 83}
SEED = 73


class AllocationMismatch(ValueError):
    def __init__(self, source, expected, observed, *, missing=0, unexpected=0, changed=0):
        self.source = source
        self.expected = dict(expected)
        self.observed = {arm: observed.get(arm, 0) for arm in expected}
        self.observed.update({arm: count for arm, count in observed.items() if arm not in expected})
        self.missing = missing
        self.unexpected = unexpected
        self.changed = changed
        super().__init__(f"Sample ratio or assignment mismatch in {source}. "
                         f"Planned {self.expected}; observed {self.observed}. "
                         f"Missing customers: {missing}, unexpected rows: {unexpected}, changed arms: {changed}.")


def digest(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def assign_arms(customer_ids, counts, seed):
    ids = sorted(customer_ids)
    if len(ids) != sum(counts.values()) or len(set(ids)) != len(ids):
        raise ValueError("The eligible customers do not match the allocation. Review the audience.")
    random.Random(seed).shuffle(ids)
    arms = (arm for arm in COUNTS for _ in range(counts[arm]))
    return dict(zip(ids, arms, strict=True))


def select_draft(db):
    saved = latest_draft(db)
    if saved:
        return saved["draft_json"], {"dashboard_revision": saved["revision"]}
    return json.loads(PREVIEWED_DRAFT.read_text(encoding="utf-8")), {"preview_file": PREVIEWED_DRAFT.name}


def prepare_registration(draft, source):
    if (draft["status"] != "DRAFT" or draft["mode"] != "SIMULATED"
            or draft["audience"]["channel"] != "EMAIL" or draft["offer_id"] is not None
            or set(draft["variants"]) != {"A", "B"}):
        raise ValueError("Registration requires two variants of the simulated, no-offer email draft.")
    profiles, timing, group_size = read_audience(draft["audience"], registration=True)
    memberships = assign_arms([row["customer_id"] for row in profiles], COUNTS, SEED)
    start = datetime.fromisoformat(timing["experiment_start"]).replace(tzinfo=ZoneInfo(timing["timezone"]))
    previewed = [render_preview(row, draft) for row in profiles]
    assignments = []
    for profile in previewed:
        customer_id = profile["customer_id"]
        arm = memberships[customer_id]
        subject = body = None
        if arm in {"A", "B"}:
            subject, body = profile[f"{arm}_subject"], profile[f"{arm}_body"]
            if not subject.strip() or not body.strip() or len(subject) > 80 or len(body) > 240:
                raise ValueError(f"{customer_id} has invalid copy for arm {arm}.")
        assignments.append({
            "customer_id": customer_id, "arm": arm,
            "category": profile["selected_category"] or None, "subject": subject, "body": body,
        })
    assignments.sort(key=lambda row: row["customer_id"])
    plan = {
        "status": "REGISTERED",
        "campaign_id": draft["campaign_id"],
        "mode": "SIMULATED",
        "objective": draft["objective"],
        "audience": draft["audience"],
        "feature_cutoff_exclusive": timing["feature_cutoff_exclusive"],
        "lab_timezone": timing["timezone"],
        "eligible_as_of": start.isoformat(),
        "source_group_size": group_size,
        "excluded_count": group_size - len(profiles),
        "eligibility_checks": ["email opt-in", "no open support case", "no suppression",
                               "below seven-day email cap", "unique synthetic email", "outside quiet hours"],
        "draft_source": source,
        "draft_sha256": digest(draft),
        "offer_id": draft["offer_id"],
        "counts": COUNTS,
        "seed": SEED,
        "assignment_method": "Sort customer IDs, shuffle with Python random.Random(seed), then allocate A, B, CONTROL, ROLLOUT in order.",
        "assignments_sha256": digest(assignments),
        "primary_metric": "Share of all assigned customers with at least one purchase placed in the purchase window and retained at refund maturity.",
        "purchase_window_end_exclusive": (start + timedelta(days=7)).isoformat(),
        "refund_maturity_end_exclusive": (start + timedelta(days=14)).isoformat(),
        "analysis": {
            "planned_control_rate": 0.10,
            "minimum_lift_percentage_points": 5,
            "method": "Two-sided Fisher exact tests, A vs CONTROL and B vs CONTROL. Analyze once at maturity.",
            "familywise_alpha": 0.05,
            "alpha_per_comparison": 0.025,
            "report": "Report rate and count per arm, absolute lift and a 97.5% Newcombe interval per comparison.",
            "denominator": "All assigned customers in each tested arm, including failed deliveries.",
            "rollout": "Requires positive lift of at least five percentage points, p <= 0.025, passing guardrails and human approval. If neither variant qualifies, keep rollout on hold.",
        },
        "guardrails": {
            "minimum_contribution_difference_per_assigned_customer_inr": 0,
            "maximum_opt_out_share_of_assigned_treatment": 0.02,
            "pre_send": "Recheck eligibility. Control stays unmessaged and rollout reserve remains untouched unless approved.",
        },
    }
    return plan, assignments


def verify(db, experiment):
    plan = experiment["plan"]
    rows = db.execute("""
        SELECT customer_id, arm, category, subject, body
        FROM ml_experiment_assignments WHERE experiment_id = %s ORDER BY customer_id
    """, (experiment["experiment_id"],)).fetchall()
    counts = Counter(row["arm"] for row in rows)
    if counts != plan["counts"]:
        raise AllocationMismatch("registered assignments", plan["counts"], counts)
    replay = assign_arms([row["customer_id"] for row in rows], plan["counts"], plan["seed"])
    changed = sum(row["arm"] != replay[row["customer_id"]] for row in rows)
    if changed:
        raise AllocationMismatch("registered assignments", plan["counts"], counts, changed=changed)
    if (digest(rows) != plan["assignments_sha256"]
            or digest(experiment["draft_snapshot"]) != plan["draft_sha256"]):
        raise ValueError("The stored experiment failed assignment or snapshot verification.")
    return rows


def read_experiment(db, experiment_id=EXPERIMENT_ID):
    return db.execute("SELECT * FROM ml_experiments WHERE experiment_id = %s", (experiment_id,)).fetchone()


def register(url):
    initialize(url)
    with connect(url) as db:
        lock_writes(db)
        db.execute(Path(__file__).with_name("experiment_schema.sql").read_text(encoding="utf-8"))
        experiment = read_experiment(db)
        if experiment:
            verify(db, experiment)
            return
        draft, source = select_draft(db)
        plan, rows = prepare_registration(draft, source)
        if reason := registration_conflict(db, EXPERIMENT_ID, plan, rows):
            raise ValueError(reason)
        db.execute("INSERT INTO ml_experiments (experiment_id, plan, draft_snapshot) VALUES (%s, %s, %s)",
                   (EXPERIMENT_ID, Jsonb(plan), Jsonb(draft)))
        with db.cursor() as cursor:
            cursor.executemany("""
                INSERT INTO ml_experiment_assignments (experiment_id, customer_id, arm, category, subject, body)
                VALUES (%s, %s, %s, %s, %s, %s)
            """, [(EXPERIMENT_ID, row["customer_id"], row["arm"], row["category"],
                   row["subject"], row["body"]) for row in rows])
        verify(db, read_experiment(db))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true", help="Only read and verify the registered experiment.")
    parser.add_argument("--experiment-id", default=EXPERIMENT_ID, help="ID of the experiment to verify.")
    parser.add_argument("--export-assignments", type=Path, help="Save the verified customer IDs and arms to a new CSV.")
    args = parser.parse_args()
    url = database_url()
    if not args.verify:
        if args.experiment_id != EXPERIMENT_ID:
            parser.error("Register new experiments from a scheduled campaign in the dashboard.")
        register(url)
    with connect(url) as db:
        experiment = read_experiment(db, args.experiment_id)
        if not experiment:
            parser.exit(1, "Experiment has not been registered.\n")
        rows = verify(db, experiment)
    if args.export_assignments:
        with args.export_assignments.open("x", encoding="utf-8-sig", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(["customer_id", "arm"])
            writer.writerows((row["customer_id"], row["arm"]) for row in rows)
    print(f"{args.experiment_id}: verified {len(rows)} distinct customer assignments")
    for arm, count in experiment["plan"]["counts"].items():
        print(f"{arm}: {count}")
    print("Draft source:", experiment["plan"]["draft_source"])


if __name__ == "__main__":
    main()
