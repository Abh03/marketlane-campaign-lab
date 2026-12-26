CREATE TABLE IF NOT EXISTS ml_campaigns (
    campaign_id UUID PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    created_by TEXT NOT NULL REFERENCES ml_staff(username)
);

CREATE TABLE IF NOT EXISTS ml_campaign_versions (
    campaign_id UUID NOT NULL REFERENCES ml_campaigns(campaign_id),
    revision INTEGER NOT NULL CHECK (revision > 0),
    content JSONB NOT NULL,
    saved_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    saved_by TEXT NOT NULL REFERENCES ml_staff(username),
    PRIMARY KEY (campaign_id, revision)
);

CREATE TABLE IF NOT EXISTS ml_campaign_actions (
    campaign_id UUID NOT NULL,
    revision INTEGER NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('REQUEST_REVIEW', 'APPROVE', 'REJECT', 'SCHEDULE')),
    actor TEXT NOT NULL REFERENCES ml_staff(username),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    detail JSONB NOT NULL,
    PRIMARY KEY (campaign_id, revision, action),
    FOREIGN KEY (campaign_id, revision) REFERENCES ml_campaign_versions(campaign_id, revision)
);

CREATE OR REPLACE FUNCTION ml_campaign_prevent_rewrite() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Campaign versions and action records are immutable';
END;
$$;

DROP TRIGGER IF EXISTS ml_campaign_versions_immutable ON ml_campaign_versions;
CREATE TRIGGER ml_campaign_versions_immutable BEFORE UPDATE OR DELETE ON ml_campaign_versions
    FOR EACH ROW EXECUTE FUNCTION ml_campaign_prevent_rewrite();

DROP TRIGGER IF EXISTS ml_campaign_actions_immutable ON ml_campaign_actions;
CREATE TRIGGER ml_campaign_actions_immutable BEFORE UPDATE OR DELETE ON ml_campaign_actions
    FOR EACH ROW EXECUTE FUNCTION ml_campaign_prevent_rewrite();
