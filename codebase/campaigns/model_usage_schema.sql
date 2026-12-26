CREATE TABLE IF NOT EXISTS ml_model_attempts (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    provider TEXT NOT NULL,
    model TEXT,
    started_at TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('RESERVED', 'COMPLETED', 'RATE_LIMITED', 'FAILED')),
    retry_at TIMESTAMPTZ,
    input_tokens BIGINT,
    output_tokens BIGINT,
    latency_ms BIGINT,
    gross_estimate_usd NUMERIC
);

CREATE INDEX IF NOT EXISTS ml_model_attempts_started ON ml_model_attempts(started_at);
CREATE INDEX IF NOT EXISTS ml_model_attempts_retry ON ml_model_attempts(provider, retry_at) WHERE retry_at IS NOT NULL;
