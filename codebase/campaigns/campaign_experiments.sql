CREATE TABLE IF NOT EXISTS ml_campaign_experiments (
    campaign_id UUID NOT NULL,
    revision INTEGER NOT NULL,
    experiment_id TEXT NOT NULL UNIQUE REFERENCES ml_experiments(experiment_id),
    registered_by TEXT NOT NULL REFERENCES ml_staff(username),
    PRIMARY KEY (campaign_id, revision),
    FOREIGN KEY (campaign_id, revision) REFERENCES ml_campaign_versions(campaign_id, revision)
);
