CREATE TABLE IF NOT EXISTS ml_classroom_recipients (
    alias TEXT PRIMARY KEY,
    destination TEXT NOT NULL,
    inbox_key TEXT UNIQUE NOT NULL,
    persona JSONB NOT NULL,
    verification_digest TEXT,
    verification_expires_at TIMESTAMPTZ,
    verified_at TIMESTAMPTZ,
    consented_at TIMESTAMPTZ,
    opted_out_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS ml_classroom_approvals (
    fixture_id TEXT PRIMARY KEY,
    mode TEXT NOT NULL CHECK (mode = 'LIVE_TEST'),
    copy JSONB NOT NULL,
    approved_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS ml_classroom_deliveries (
    fixture_id TEXT NOT NULL REFERENCES ml_classroom_approvals(fixture_id),
    alias TEXT NOT NULL REFERENCES ml_classroom_recipients(alias),
    status TEXT NOT NULL CHECK (status IN
        ('APPROVED', 'IN_FLIGHT', 'ACCEPTED', 'REPLIED', 'REJECTED', 'UNCERTAIN')),
    request_key TEXT UNIQUE NOT NULL,
    attempted_at TIMESTAMPTZ,
    provider_id TEXT,
    accepted_at TIMESTAMPTZ,
    receipt_digest TEXT,
    replied_at TIMESTAMPTZ,
    PRIMARY KEY (fixture_id, alias)
);

ALTER TABLE ml_classroom_deliveries
    ADD COLUMN IF NOT EXISTS provider_name TEXT,
    ADD COLUMN IF NOT EXISTS delivery_outcome TEXT,
    ADD COLUMN IF NOT EXISTS outcome_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS scheduled_for TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS ml_classroom_provider_events (
    source TEXT NOT NULL,
    event_id TEXT NOT NULL,
    request_key TEXT NOT NULL REFERENCES ml_classroom_deliveries(request_key),
    provider_id TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK (event_type IN ('ACCEPTED', 'DELIVERED', 'DELAYED', 'BOUNCED', 'FAILED', 'SUPPRESSED')),
    occurred_at TIMESTAMPTZ NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (source, event_id)
);

CREATE TABLE IF NOT EXISTS ml_classroom_audit (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    alias TEXT,
    action TEXT NOT NULL,
    detail TEXT,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS ml_classroom_links (
    token_digest TEXT PRIMARY KEY,
    action TEXT NOT NULL CHECK (action IN ('catalog', 'unsubscribe')),
    alias TEXT NOT NULL REFERENCES ml_classroom_recipients(alias),
    fixture_id TEXT,
    expires_at TIMESTAMPTZ NOT NULL,
    used_at TIMESTAMPTZ,
    FOREIGN KEY (fixture_id, alias) REFERENCES ml_classroom_deliveries(fixture_id, alias),
    CHECK ((action = 'catalog') = (fixture_id IS NOT NULL))
);
