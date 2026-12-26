"""Measure the Beauty email audience inside the saved repeat-buyer group."""

import csv
import os
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path


CAMPAIGNS = Path(__file__).resolve().parent
SEGMENTATION = CAMPAIGNS.parent / "segmentation"
LEGACY_SEGMENT_OUTPUT = SEGMENTATION / "output"
SEGMENT_OUTPUT = Path(os.getenv("MARKETLANE_SEGMENT_OUTPUT_DIR") or LEGACY_SEGMENT_OUTPUT).resolve()
ASSIGNMENTS = SEGMENT_OUTPUT / "segment_assignments.csv"
SOURCE = (
    CAMPAIGNS.parents[1] / "market-lane-campaign" / "MarketLane_Campaign_Student_Pack"
    / "data" / "marketlane_campaigns.db"
)
GROUP = "group_2"


def segment_profile_path():
    built = SEGMENT_OUTPUT / "customer_profiles.csv"
    if built.exists() or SEGMENT_OUTPUT != LEGACY_SEGMENT_OUTPUT:
        return built
    return SEGMENTATION.parent / "data" / "customer_profiles.csv"


def main():
    with ASSIGNMENTS.open(encoding="utf-8-sig", newline="") as file:
        selected = [row for row in csv.DictReader(file) if row["segment_id"] == GROUP]
    run_ids = {row["run_id"] for row in selected}
    if len(run_ids) != 1:
        raise ValueError(f"Expected {GROUP} assignments from a single segmentation run.")

    interest_sql = (CAMPAIGNS / "category_interest.sql").read_text(encoding="utf-8")
    contact_sql = (SEGMENTATION / "contact_screen.sql").read_text(encoding="utf-8")
    with closing(sqlite3.connect(SOURCE.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TEMP TABLE segment_membership (customer_id TEXT PRIMARY KEY, segment TEXT)")
        db.executemany("INSERT INTO segment_membership VALUES (?, ?)", [
            (row["customer_id"], GROUP) for row in selected
        ])
        db.execute((SEGMENTATION / "customer_contact_snapshot.sql").read_text(encoding="utf-8"))
        db.execute((CAMPAIGNS / "customer_category_history.sql").read_text(encoding="utf-8"))
        interest = db.execute(interest_sql, {"category": "Beauty", "min_orders": 2}).fetchall()
        db.executemany(
            "UPDATE segment_membership SET segment = ? WHERE customer_id = ?",
            [(row["interest_result"], row["customer_id"]) for row in interest],
        )
        screen = {row["segment"]: row for row in db.execute(contact_sql)}

    counts = Counter(row["interest_result"] for row in interest)
    beauty = screen.get("passes_interest")
    print(f"{next(iter(run_ids))} | {GROUP} | {len(selected)} customers")
    for label, count in sorted(counts.items()):
        print(f"{label}: {count}")
    for field in ("email_opt_ins", "email_pass"):
        print(f"Beauty {field}: {beauty[field] if beauty is not None else 0}")
        print(f"Full group {field}: {sum(row[field] for row in screen.values())}")
    example = next((row for row in interest if row["customer_id"] == "CU004589"), None)
    if example is not None:
        print("Example:", dict(example))


if __name__ == "__main__":
    main()
