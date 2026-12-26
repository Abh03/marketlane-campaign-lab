CREATE TABLE IF NOT EXISTS ml_simulation_runs (
    run_id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL REFERENCES ml_experiments(experiment_id),
    mode TEXT NOT NULL CHECK (mode = 'SIMULATED'),
    policy_version TEXT NOT NULL,
    seed INTEGER NOT NULL,
    policy JSONB NOT NULL,
    input_sha256 TEXT NOT NULL,
    results_sha256 TEXT NOT NULL,
    outcomes_through_exclusive TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (run_id, experiment_id)
);

ALTER TABLE ml_simulation_runs ADD COLUMN IF NOT EXISTS outcomes_through_exclusive TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS ml_simulation_customers (
    run_id TEXT NOT NULL,
    experiment_id TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    inputs JSONB NOT NULL,
    probabilities JSONB NOT NULL,
    PRIMARY KEY (run_id, customer_id),
    FOREIGN KEY (run_id, experiment_id) REFERENCES ml_simulation_runs(run_id, experiment_id),
    FOREIGN KEY (experiment_id, customer_id)
        REFERENCES ml_experiment_assignments(experiment_id, customer_id)
);

CREATE TABLE IF NOT EXISTS ml_simulation_events (
    run_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK (event_type IN (
        'SEND_BLOCKED', 'EMAIL_ATTEMPTED', 'DELIVERED', 'BOUNCED', 'OPENED', 'CLICKED',
        'OPTED_OUT', 'PURCHASED', 'REFUNDED'
    )),
    occurred_at TIMESTAMPTZ NOT NULL,
    purchase_event_id TEXT,
    details JSONB NOT NULL,
    PRIMARY KEY (run_id, event_id),
    FOREIGN KEY (run_id, customer_id) REFERENCES ml_simulation_customers(run_id, customer_id),
    FOREIGN KEY (run_id, purchase_event_id) REFERENCES ml_simulation_events(run_id, event_id),
    CHECK ((event_type = 'REFUNDED') = (purchase_event_id IS NOT NULL))
);
