"""Export the baseline customer profiles from the official read-only snapshot."""

import argparse
import csv
import sqlite3
from contextlib import closing
from pathlib import Path


DATA_DIR = Path(__file__).resolve().parent
SOURCE = (DATA_DIR.parents[1] / "market-lane-campaign" / "MarketLane_Campaign_Student_Pack"
          / "data" / "marketlane_campaigns.db")


def export_profiles(source, output):
    query = (DATA_DIR / "customer_profile.sql").read_text(encoding="utf-8")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
        expected_count = db.execute("""
            SELECT COUNT(*) FROM customers
            WHERE registered_at < (
                SELECT value FROM metadata WHERE key = 'feature_cutoff_exclusive'
            )
        """).fetchone()[0]
        result = db.execute(query)
        columns = [column[0] for column in result.description]
        rows = result.fetchall()

    unique_customers = len({row[0] for row in rows})
    if not expected_count or len(rows) != expected_count or unique_customers != expected_count:
        raise ValueError(
            f"Expected {expected_count} profiles, got {len(rows)} rows "
            f"and {unique_customers} unique customers."
        )

    with output.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(columns)
        writer.writerows(rows)
    print(f"Exported {len(rows):,} profiles to {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--output", type=Path, default=DATA_DIR / "customer_profiles.csv")
    args = parser.parse_args()
    export_profiles(args.source.resolve(), args.output)


if __name__ == "__main__":
    main()
