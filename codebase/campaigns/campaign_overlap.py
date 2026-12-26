"""Keep experimental audiences separate on the registered lab clock."""

from datetime import datetime


def audience_conflict(db, experiment_id, plan, assignments):
    starts = datetime.fromisoformat(plan["eligible_as_of"])
    ends = datetime.fromisoformat(plan["refund_maturity_end_exclusive"])
    candidates = [row["customer_id"] for row in assignments]
    return db.execute("""
        SELECT a.experiment_id, count(*) AS customers
        FROM ml_experiment_assignments a JOIN ml_experiments x USING (experiment_id)
        WHERE a.experiment_id <> %s AND a.customer_id = ANY(%s)
          AND x.plan->>'mode' = 'SIMULATED'
          AND (x.plan->>'eligible_as_of')::timestamptz < %s
          AND (x.plan->>'refund_maturity_end_exclusive')::timestamptz > %s
        GROUP BY a.experiment_id ORDER BY a.experiment_id LIMIT 1
    """, (experiment_id, candidates, ends, starts)).fetchone()


def prior_protected_exposure(db, experiment_id, plan, assignments):
    """Reject a backdated holdout if a receipt already falls inside its window."""
    starts = datetime.fromisoformat(plan["eligible_as_of"])
    ends = datetime.fromisoformat(plan["refund_maturity_end_exclusive"])
    protected = [row["customer_id"] for row in assignments if row["arm"] in {"CONTROL", "ROLLOUT"}]
    for table, query in (
        ("ml_simulation_events", """
            SELECT r.experiment_id FROM ml_simulation_events e JOIN ml_simulation_runs r USING (run_id)
            WHERE r.experiment_id <> %s AND e.customer_id = ANY(%s) AND e.event_type = 'EMAIL_ATTEMPTED'
              AND e.occurred_at >= %s AND e.occurred_at < %s LIMIT 1
        """),
        ("ml_rollout_receipts", """
            SELECT j.experiment_id FROM ml_rollout_receipts r JOIN ml_rollout_jobs j USING (request_key)
            WHERE j.experiment_id <> %s AND j.customer_id = ANY(%s)
              AND r.attempted_at >= %s AND r.attempted_at < %s LIMIT 1
        """),
    ):
        if db.execute("SELECT to_regclass(%s) IS NOT NULL AS ready", (table,)).fetchone()["ready"]:
            if db.execute(query, (experiment_id, protected, starts, ends)).fetchone():
                return True
    return False


def protected_membership(db, experiment_id, customers, at):
    return db.execute("""
        SELECT a.experiment_id, a.arm
        FROM ml_experiment_assignments a JOIN ml_experiments x USING (experiment_id)
        WHERE a.experiment_id <> %s AND a.customer_id = ANY(%s)
          AND a.arm IN ('CONTROL', 'ROLLOUT') AND x.plan->>'mode' = 'SIMULATED'
          AND (x.plan->>'eligible_as_of')::timestamptz <= %s
          AND (x.plan->>'refund_maturity_end_exclusive')::timestamptz > %s
        ORDER BY a.experiment_id, a.arm LIMIT 1
    """, (experiment_id, customers, at, at)).fetchone()


def registration_conflict(db, experiment_id, plan, assignments):
    if conflict := audience_conflict(db, experiment_id, plan, assignments):
        return (f"Audience overlaps experiment {conflict['experiment_id']} for {conflict['customers']} customers "
                "during its protected window. Choose a different group for this lab window.")
    if prior_protected_exposure(db, experiment_id, plan, assignments):
        return "Another campaign already contacted proposed control or reserve customers during this lab window."
    return None
