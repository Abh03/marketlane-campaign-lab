CREATE TABLE IF NOT EXISTS ml_experiment_evaluations (
    run_id TEXT NOT NULL REFERENCES ml_simulation_runs(run_id),
    evaluator_version TEXT NOT NULL,
    evaluated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    report JSONB NOT NULL,
    PRIMARY KEY (run_id, evaluator_version)
);
