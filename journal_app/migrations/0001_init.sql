-- Journal entries. Append-only: an entry is never edited; deletion sets deleted_at_utc.
-- seq is a change counter (new entry or deletion) used by the PC's incremental sync.
CREATE TABLE entries (
    id                TEXT    PRIMARY KEY,  -- UUID generated on the phone (idempotent retries)
    user_email        TEXT    NOT NULL,     -- verified login email from Cloudflare Access
    kind              TEXT    NOT NULL CHECK (kind IN ('morning', 'session')),
    entry_date        TEXT    NOT NULL,     -- YYYY-MM-DD, chosen with the date picker
    submitted_at_utc  TEXT    NOT NULL,     -- phone clock, ISO 8601 UTC
    utc_offset_min    INTEGER NOT NULL,     -- phone local time minus UTC, in minutes
    received_at_utc   TEXT    NOT NULL,     -- server clock
    questions_version INTEGER NOT NULL,
    answers           TEXT    NOT NULL,     -- JSON object: field id -> value
    deleted_at_utc    TEXT,
    seq               INTEGER NOT NULL UNIQUE
);

CREATE INDEX entries_user_seq ON entries (user_email, seq);
CREATE INDEX entries_user_date ON entries (user_email, entry_date);
