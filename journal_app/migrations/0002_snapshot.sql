-- The phone snapshot (M8b, D52): one row per user, replaced on each publish from the PC.
-- The body is the PC's JSON as received, after the Worker's size and shape checks.
CREATE TABLE snapshots (
    user_email      TEXT PRIMARY KEY,  -- the service token's user (SERVICE_TOKEN_USERS)
    body            TEXT NOT NULL,     -- JSON object, schema version in body.schema
    received_at_utc TEXT NOT NULL      -- server clock
);
