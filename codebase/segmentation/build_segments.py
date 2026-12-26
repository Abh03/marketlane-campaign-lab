"""Fit and export a versioned three-group segmentation from customer profiles."""

import argparse
import csv
import hashlib
import io
import json
from pathlib import Path

import numpy as np
import sklearn
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

from explore_segments import FEATURES, PROFILE_FILE, REFERENCE_SEED, fit_clusters, groups_by_recency


OUTPUT_DIR = Path(__file__).resolve().parent / "output"
GROUP_COUNT = 3
NO_DELIVERED = "no_known_delivered_order"


def read_profiles(contents):
    reader = csv.DictReader(io.StringIO(contents.decode("utf-8-sig"), newline=""))
    required = {"customer_id", *FEATURES}
    missing = required.difference(reader.fieldnames or [])
    if missing:
        raise ValueError(f"Missing profile columns: {', '.join(sorted(missing))}")

    buyers = []
    other_profiles = []
    seen = set()
    for row in reader:
        customer_id = (row["customer_id"] or "").strip()
        if not customer_id or customer_id in seen:
            raise ValueError(f"Line {reader.line_num} must have a unique nonempty customer_id.")
        seen.add(customer_id)
        try:
            days = float(row[FEATURES[0]]) if row[FEATURES[0]] else None
            orders, sessions = (int(row[field]) for field in FEATURES[1:])
        except (ValueError, TypeError) as error:
            raise ValueError(f"Invalid profile numbers for {customer_id}.") from error
        if orders < 0 or sessions < 0 or (days is not None and (not np.isfinite(days) or days < 0)):
            raise ValueError(f"Expected finite, nonnegative profile numbers for {customer_id}.")
        if (days is None) != (orders == 0):
            raise ValueError(f"Recency must be blank exactly when delivered_orders is zero for {customer_id}.")
        if days is None:
            other_profiles.append((customer_id, sessions))
        else:
            buyers.append((customer_id, days, orders, sessions))
    return sorted(buyers), sorted(other_profiles)


def write_csv(path, columns, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(columns)
        writer.writerows(rows)


def export_segments(profile_file, output_dir):
    contents = profile_file.read_bytes()
    buyers, other_profiles = read_profiles(contents)
    values = np.array([row[1:] for row in buyers], dtype=float)
    if len(buyers) < GROUP_COUNT or len(np.unique(values, axis=0)) < GROUP_COUNT:
        raise ValueError("Three groups require at least three distinct profiles with known delivered orders.")

    scaler = StandardScaler()
    features = scaler.fit_transform(np.log1p(values))
    with threadpool_limits(limits=1):
        model = fit_clusters(features, GROUP_COUNT)
    labels = model.labels_
    if len(np.unique(labels)) != GROUP_COUNT:
        raise ValueError("The profiles did not form three distinct groups.")
    group_order = groups_by_recency(values, labels, GROUP_COUNT)
    segment_ids = {label: f"group_{number}" for number, label in enumerate(group_order, start=1)}

    run = {
        "method_version": "marketlane-segmentation-v1",
        "input_sha256": hashlib.sha256(contents).hexdigest(),
        "features": FEATURES,
        "transform": "log1p followed by standardization",
        "algorithm": "KMeans",
        "seed": REFERENCE_SEED,
        "starts": model.n_init,
        "scikit_learn_version": sklearn.__version__,
        "numpy_version": np.__version__,
        "scaler_means": scaler.mean_.tolist(),
        "scaler_scales": scaler.scale_.tolist(),
        "centers": {segment_ids[group]: model.cluster_centers_[group].tolist() for group in group_order},
        "missing_recency_segment": NO_DELIVERED,
    }
    run_id = "seg-" + hashlib.sha256(json.dumps(run, sort_keys=True).encode("utf-8")).hexdigest()[:16]
    assignments = [
        (row[0], segment_ids[label], run_id) for row, label in zip(buyers, labels, strict=True)
    ]
    assignments.extend((customer_id, NO_DELIVERED, run_id) for customer_id, _ in other_profiles)

    summary = []
    for label in group_order:
        members = values[labels == label]
        summary.append((segment_ids[label], len(members), *np.median(members, axis=0).round(2), run_id))
    if other_profiles:
        median_sessions = np.median([sessions for _, sessions in other_profiles])
        summary.append((NO_DELIVERED, len(other_profiles), "", 0, median_sessions, run_id))

    run_file = output_dir / "segment_run.json"
    if run_file.is_file() and json.loads(run_file.read_text(encoding="utf-8"))["run_id"] != run_id:
        raise ValueError("The output directory already contains another run. Choose a new --output-dir.")
    output_dir.mkdir(parents=True, exist_ok=True)
    write_csv(output_dir / "segment_assignments.csv", ("customer_id", "segment_id", "run_id"), sorted(assignments))
    write_csv(
        output_dir / "segment_summary.csv",
        ("segment_id", "customers", *(f"median_{field}" for field in FEATURES), "run_id"),
        summary,
    )
    run_file.write_text(
        json.dumps({"run_id": run_id, **run}, indent=2) + "\n", encoding="utf-8"
    )
    print(f"{run_id}: exported {len(assignments):,} customer assignments to {output_dir}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profiles", type=Path, default=PROFILE_FILE)
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR)
    args = parser.parse_args()
    export_segments(args.profiles, args.output_dir)


if __name__ == "__main__":
    main()
