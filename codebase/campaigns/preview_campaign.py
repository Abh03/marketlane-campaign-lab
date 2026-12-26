"""Render examples from the saved repeat-buyer email draft."""

import argparse
import csv
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from inspect_beauty_audience import ASSIGNMENTS, CAMPAIGNS, SEGMENTATION, SOURCE


DRAFT = CAMPAIGNS / "drafts" / "repeat_buyers_email.json"
EXCLUSION_LABELS = {
    "email_opt_in": "Missing email opt-in",
    "open_support": "Open support case",
    "email_suppressed": "Active contact block",
    "email_capped": "Recent email limit reached",
}
SUPPORT_FIRST_GUIDANCE = "Resolve the open support case first. Recheck eligibility before sending promotional email."
REGISTRATION_CONTACTS_SQL = """
    SELECT s.customer_id, cc.endpoint_alias,
           cc.synthetic = 1 AND cc.endpoint_alias LIKE '_%@_%.test' AS lab_email,
           CASE WHEN p.quiet_start_hour > p.quiet_end_hour
                THEN lab.hour >= p.quiet_end_hour AND lab.hour < p.quiet_start_hour
                WHEN p.quiet_start_hour < p.quiet_end_hour
                THEN lab.hour >= p.quiet_end_hour OR lab.hour < p.quiet_start_hour
                ELSE 0 END AS outside_quiet_hours
    FROM customer_contact_snapshot s
    CROSS JOIN (
        SELECT value AS starts_at, CAST(strftime('%H',value) AS INTEGER) AS hour
        FROM metadata WHERE key = 'experiment_start'
    ) lab
    LEFT JOIN channel_consents cc ON cc.customer_id = s.customer_id
        AND cc.channel = 'EMAIL' AND cc.effective_at <= lab.starts_at
    LEFT JOIN customer_preferences p ON p.customer_id = s.customer_id
        AND p.updated_at <= lab.starts_at
    WHERE s.email_pass
"""


def read_audience(audience, *, registration=False):
    with ASSIGNMENTS.open(encoding="utf-8-sig", newline="") as file:
        selected = [row for row in csv.DictReader(file) if row["segment_id"] == audience["segment_id"]]
    if {row["run_id"] for row in selected} != {audience["segment_run_id"]}:
        raise ValueError("The saved assignments do not match the draft's segment and run.")

    with closing(sqlite3.connect(SOURCE.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TEMP TABLE segment_membership (customer_id TEXT PRIMARY KEY, segment TEXT)")
        db.executemany("INSERT INTO segment_membership VALUES (?, ?)", [
            (row["customer_id"], row["segment_id"]) for row in selected
        ])
        db.execute((SEGMENTATION / "customer_contact_snapshot.sql").read_text(encoding="utf-8"))
        db.execute((CAMPAIGNS / "customer_category_history.sql").read_text(encoding="utf-8"))
        rows = db.execute("""
            WITH ranked_categories AS (
                SELECT *, RANK() OVER (
                    PARTITION BY customer_id ORDER BY order_count DESC
                ) AS category_rank
                FROM customer_category_history
            )
            SELECT s.customer_id, COALESCE(MAX(c.order_count), 0) AS top_order_count,
                   GROUP_CONCAT(c.category, ' | ') AS top_categories
            FROM customer_contact_snapshot s
            LEFT JOIN ranked_categories c ON c.customer_id = s.customer_id AND c.category_rank = 1
            WHERE s.email_pass
            GROUP BY s.customer_id
            ORDER BY s.customer_id
        """).fetchall()
        if not registration:
            return rows
        timing = dict(db.execute("""
            SELECT key, value FROM metadata
            WHERE key IN ('experiment_start', 'feature_cutoff_exclusive', 'timezone')
        """))
        recipients = db.execute(REGISTRATION_CONTACTS_SQL).fetchall()
    eligible = [r for r in recipients if r["lab_email"] and r["outside_quiet_hours"]]
    if len({r["endpoint_alias"].lower() for r in eligible}) != len(eligible):
        raise ValueError("The lab audience contains duplicate email aliases. Review before registration.")
    ids = {r["customer_id"] for r in eligible}
    return [row for row in rows if row["customer_id"] in ids], timing, len(selected)


def render_preview(customer, draft):
    categories = sorted(customer["top_categories"].split(" | ")) if customer["top_categories"] else []
    rule = draft["personalization"]
    if not categories or customer["top_order_count"] < rule["min_orders_in_unique_top_category"]:
        reason = "too little order history"
    elif len(categories) > 1:
        reason = "tie between top categories"
    else:
        reason = "unique top category"
    category = categories[0] if reason == "unique top category" else ""
    labels = {
        "category_label": category.lower() or rule["fallback_category_label"],
        "topic_label": category.lower() or rule["fallback_topic_label"],
        "category_subject_prefix": f"{category}: " if category else "",
        "category_topic": f"the {category} category" if category else rule["fallback_topic_label"],
    }
    preview = {
        "customer_id": customer["customer_id"],
        "selected_category": category,
        "top_categories": " / ".join(categories),
        "orders_per_top_category": customer["top_order_count"],
        "wording_reason": reason,
    }
    for variant_id, template in draft["variants"].items():
        for field in ("subject", "body"):
            preview[f"{variant_id}_{field}"] = template[field].format(**labels)
    return preview


def choose_examples(previews):
    predicates = (
        lambda row: row["selected_category"] == "Beauty",
        lambda row: row["selected_category"] == "Fitness & Wellness",
        lambda row: row["wording_reason"] == "tie between top categories",
        lambda row: row["wording_reason"] == "too little order history",
    )
    return [
        example for matches in predicates
        if (example := next((row for row in previews if matches(row)), None)) is not None
    ]


def build_preview(draft, max_lengths=None):
    if draft["status"] != "DRAFT" or draft["audience"]["channel"] != "EMAIL":
        raise ValueError("This preview expects an email draft.")
    previews = [render_preview(customer, draft) for customer in read_audience(draft["audience"])]
    if max_lengths and any(
        len(preview[f"{variant}_{field}"]) > limit
        for preview in previews for variant in draft["variants"] for field, limit in max_lengths.items()
    ):
        raise ValueError("Personalized messages exceeded the draft length limits.")
    examples = choose_examples(previews)
    if not examples:
        raise ValueError("No matching example customers passed the draft's email screen.")
    personalized = sum(bool(row["selected_category"]) for row in previews)
    return examples, len(previews), personalized


def write_preview(draft_path, examples):
    preview_path = draft_path.with_suffix(".preview.csv")
    with preview_path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=examples[0].keys())
        writer.writeheader()
        writer.writerows(examples)
    return preview_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--draft", type=Path, default=DRAFT)
    args = parser.parse_args()
    draft = json.loads(args.draft.read_text(encoding="utf-8"))
    examples, audience_size, personalized = build_preview(draft)
    write_preview(args.draft, examples)
    print(f"Email screen: {audience_size} | category wording: {personalized} | general wording: {audience_size - personalized}")
    for example in examples:
        print(json.dumps(example, ensure_ascii=False))


if __name__ == "__main__":
    main()
