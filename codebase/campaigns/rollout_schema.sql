CREATE TABLE IF NOT EXISTS ml_rollout_approvals (
    experiment_id TEXT PRIMARY KEY REFERENCES ml_experiments(experiment_id),
    run_id TEXT NOT NULL,
    variant TEXT NOT NULL CHECK (variant IN ('A', 'B')),
    message_version TEXT NOT NULL,
    plan_sha256 TEXT NOT NULL,
    evaluation_sha256 TEXT NOT NULL,
    approved_at TIMESTAMPTZ NOT NULL,
    budget_paise BIGINT NOT NULL CHECK (budget_paise > 0),
    message JSONB NOT NULL,
    offer JSONB,
    FOREIGN KEY (run_id, experiment_id) REFERENCES ml_simulation_runs(run_id, experiment_id)
);

CREATE TABLE IF NOT EXISTS ml_rollout_jobs (
    request_key TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL REFERENCES ml_rollout_approvals(experiment_id),
    customer_id TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'QUEUED' CHECK (state IN ('QUEUED', 'RESERVED', 'SIMULATED', 'BLOCKED')),
    checked_at TIMESTAMPTZ,
    reserved_at TIMESTAMPTZ,
    cost_paise BIGINT NOT NULL DEFAULT 0 CHECK (cost_paise >= 0),
    subsidy_paise BIGINT NOT NULL DEFAULT 0 CHECK (subsidy_paise BETWEEN 0 AND cost_paise),
    offer_id TEXT,
    stock_sku TEXT,
    reason TEXT,
    evidence JSONB NOT NULL DEFAULT '{}',
    UNIQUE (experiment_id, customer_id),
    FOREIGN KEY (experiment_id, customer_id) REFERENCES ml_experiment_assignments(experiment_id, customer_id),
    CHECK ((state IN ('RESERVED', 'SIMULATED')) = (reserved_at IS NOT NULL)),
    CHECK ((state = 'BLOCKED') = (reason IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS ml_rollout_jobs_customer_idx ON ml_rollout_jobs (customer_id, state);

CREATE TABLE IF NOT EXISTS ml_rollout_receipts (
    request_key TEXT PRIMARY KEY REFERENCES ml_rollout_jobs(request_key),
    attempted_at TIMESTAMPTZ NOT NULL,
    mode TEXT NOT NULL DEFAULT 'SIMULATED' CHECK (mode = 'SIMULATED'),
    outcome TEXT CHECK (outcome IN ('DELIVERED', 'BOUNCED'))
);

ALTER TABLE ml_rollout_approvals ADD COLUMN IF NOT EXISTS approved_by TEXT;
ALTER TABLE ml_rollout_receipts ADD COLUMN IF NOT EXISTS outcome TEXT CHECK (outcome IN ('DELIVERED', 'BOUNCED'));
ALTER TABLE ml_rollout_jobs ADD COLUMN IF NOT EXISTS scheduled_for TIMESTAMPTZ
    CHECK (scheduled_for IS NULL OR (state = 'QUEUED' AND cost_paise = 0));
