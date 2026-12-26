CREATE TABLE IF NOT EXISTS ml_staff (
    username TEXT PRIMARY KEY,
    role TEXT NOT NULL CHECK (role IN ('VIEWER', 'ANALYST', 'MANAGER', 'APPROVER')),
    password_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ml_staff_sessions (
    token_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL REFERENCES ml_staff(username) ON DELETE CASCADE,
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS ml_staff_audit (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    username TEXT REFERENCES ml_staff(username),
    role TEXT NOT NULL,
    action TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('ALLOWED', 'DENIED')),
    campaign_id UUID,
    revision INTEGER
);

CREATE INDEX IF NOT EXISTS ml_staff_login_audit_idx ON ml_staff_audit (recorded_at)
    WHERE action = 'SIGN_IN' AND outcome = 'DENIED';
