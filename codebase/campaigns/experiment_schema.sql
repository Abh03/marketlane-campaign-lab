CREATE TABLE IF NOT EXISTS ml_experiments (
    experiment_id TEXT PRIMARY KEY,
    registered_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    plan JSONB NOT NULL,
    draft_snapshot JSONB NOT NULL
);

CREATE TABLE IF NOT EXISTS ml_experiment_assignments (
    experiment_id TEXT NOT NULL REFERENCES ml_experiments(experiment_id),
    customer_id TEXT NOT NULL,
    arm TEXT NOT NULL CHECK (arm IN ('A', 'B', 'CONTROL', 'ROLLOUT')),
    category TEXT,
    subject TEXT,
    body TEXT,
    PRIMARY KEY (experiment_id, customer_id),
    CHECK (
        (arm IN ('A', 'B') AND subject IS NOT NULL AND body IS NOT NULL)
        OR (arm IN ('CONTROL', 'ROLLOUT') AND subject IS NULL AND body IS NULL)
    )
);

CREATE INDEX IF NOT EXISTS ml_experiment_assignments_customer_idx
    ON ml_experiment_assignments (customer_id, experiment_id);
