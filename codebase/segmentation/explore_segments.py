"""Compare first-pass segment candidates using the official customer profiles."""

import argparse
import csv
import sqlite3
from contextlib import closing
from pathlib import Path

import numpy as np
from sklearn.cluster import KMeans
from sklearn.metrics import adjusted_rand_score, silhouette_score
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits


CODEBASE_DIR = Path(__file__).resolve().parents[1]
PROFILE_FILE = CODEBASE_DIR / "data" / "customer_profiles.csv"
SOURCE_DB = (
    CODEBASE_DIR.parent / "market-lane-campaign" / "MarketLane_Campaign_Student_Pack"
    / "data" / "marketlane_campaigns.db"
)
FEATURES = (
    "days_since_last_delivered_order",
    "delivered_orders",
    "sessions_90d",
)
CLUSTER_COUNTS = (2, 3, 4, 5)
REFERENCE_SEED = 73
COMPARISON_SEEDS = (13, 42, 101)


def fit_clusters(features, count, seed=REFERENCE_SEED):
    return KMeans(n_clusters=count, random_state=seed, n_init=10).fit(features)


def compare_clusters(values, features):
    for count in CLUSTER_COUNTS:
        labels = fit_clusters(features, count).labels_
        score = silhouette_score(features, labels)
        stability = [
            adjusted_rand_score(labels, fit_clusters(features, count, seed).labels_)
            for seed in COMPARISON_SEEDS
        ]
        print(f"\n{count} groups | silhouette {score:.3f} | lowest seed agreement {min(stability):.3f}")
        print("members | median recency (days) | median delivered orders | median recent sessions")
        summary = []
        for label in range(count):
            members = values[labels == label]
            summary.append((len(members), *np.median(members, axis=0)))
        for size, recency, orders, sessions in sorted(summary, key=lambda row: row[1]):
            print(f"{size:>7} | {recency:>21.1f} | {orders:>23.1f} | {sessions:>22.1f}")


def check_sensitivity(values, features):
    reference = fit_clusters(features, 3).labels_
    log_values = np.log1p(values)
    print("Refit on 80% of buyers, then compare assignments on all buyers")
    for seed in COMPARISON_SEEDS:
        sample = np.random.default_rng(seed).choice(
            len(values), size=int(0.8 * len(values)), replace=False
        )
        scaler = StandardScaler().fit(log_values[sample])
        model = fit_clusters(scaler.transform(log_values[sample]), 3)
        comparison = model.predict(scaler.transform(log_values))
        print(f"Sample seed {seed}: agreement {adjusted_rand_score(reference, comparison):.3f}")
    orders_only = features[:, :2]
    comparison = fit_clusters(orders_only, 3).labels_
    print(f"Without app activity: agreement {adjusted_rand_score(reference, comparison):.3f}")


def groups_by_recency(values, labels, count):
    # Display groups by their median recency because K-means labels are arbitrary.
    return sorted(range(count), key=lambda group: np.median(values[labels == group, 0]))


def review_three_groups(buyers, values, features):
    model = fit_clusters(features, 3)
    distances = model.transform(features)
    group_order = groups_by_recency(values, model.labels_, 3)
    print("Distances are listed in displayed group order. The smallest distance determines membership.")
    print("customer | days since order | delivered orders | recent sessions | distances to groups")

    def print_profile(index):
        recency, orders, sessions = values[index]
        distance_text = ", ".join(f"{distances[index, group]:.4f}" for group in group_order)
        print(f"{buyers[index]['customer_id']} | {recency:.2f} | {int(orders)} | {int(sessions)} | {distance_text}")

    inactive_rule = (values[:, 0] > 90) & (values[:, 1] >= 2)
    for number, group in enumerate(group_order, start=1):
        members = np.flatnonzero(model.labels_ == group)
        nearest = np.argsort(distances[members, group], kind="stable")[:2]
        print(f"\nGroup {number}: {len(members):,} members. "
              f"{inactive_rule[members].sum():,} also pass the original inactive-buyer rule.")
        for index in members[nearest]:
            print_profile(index)

    nearest_two = np.sort(distances, axis=1)[:, :2]
    boundary = np.argmin(nearest_two[:, 1] - nearest_two[:, 0])
    print("\nClosest boundary example")
    print_profile(boundary)


def compare_contact_reach(buyers, other_profiles, values, features):
    query = Path(__file__).with_name("contact_screen.sql").read_text(encoding="utf-8")
    with closing(sqlite3.connect(SOURCE_DB.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("CREATE TEMP TABLE segment_membership (customer_id TEXT PRIMARY KEY, segment INTEGER)")
        db.execute(Path(__file__).with_name("customer_contact_snapshot.sql").read_text(encoding="utf-8"))
        for count in CLUSTER_COUNTS:
            labels = fit_clusters(features, count).labels_
            group_order = groups_by_recency(values, labels, count)
            display_numbers = {group: number for number, group in enumerate(group_order, start=1)}
            membership = [
                (profile["customer_id"], display_numbers[label])
                for profile, label in zip(buyers, labels, strict=True)
            ]
            # The separate cohort appears after the learned groups in the report.
            membership += [(profile["customer_id"], count + 1) for profile in other_profiles]
            db.execute("DELETE FROM segment_membership")
            db.executemany("INSERT INTO segment_membership VALUES (?, ?)", membership)
            result = db.execute(query)
            print(f"\n{count} learned groups")
            print(" | ".join(column[0] for column in result.description))
            for segment, *counts in result:
                name = str(segment) if segment <= count else "No known delivered order"
                print(name, *counts, sep=" | ")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--review-three", action="store_true", help="Show example customers and center distances.")
    mode.add_argument("--contact-screen", action="store_true", help="Count reachable customers by segment and channel.")
    mode.add_argument("--sensitivity", action="store_true", help="Check how changes to inputs affect groups.")
    args = parser.parse_args()
    with PROFILE_FILE.open(encoding="utf-8-sig", newline="") as file:
        profiles = list(csv.DictReader(file))
    # A missing recency means there is no known delivered order to measure from.
    buyers = [profile for profile in profiles if profile[FEATURES[0]]]
    other_profiles = [profile for profile in profiles if not profile[FEATURES[0]]]
    values = np.array([[float(profile[field]) for field in FEATURES] for profile in buyers])
    # Keep large values from dominating and put days, orders and sessions on comparable scales.
    features = StandardScaler().fit_transform(np.log1p(values))
    print(f"Profiles in comparison: {len(buyers):,}")
    print(f"Profiles with no known delivered order, reviewed separately: {len(other_profiles):,}")
    print(f"Of those, zero order attempts: {sum(p['order_attempts'] == '0' for p in other_profiles)}")
    with threadpool_limits(limits=1):
        if args.review_three:
            review_three_groups(buyers, values, features)
        elif args.contact_screen:
            compare_contact_reach(buyers, other_profiles, values, features)
        elif args.sensitivity:
            check_sensitivity(values, features)
        else:
            compare_clusters(values, features)


if __name__ == "__main__":
    main()
