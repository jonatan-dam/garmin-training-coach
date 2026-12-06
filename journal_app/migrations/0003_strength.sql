-- The strength session (M15, D103): a new entry kind, 'strength'. SQLite cannot change a CHECK
-- constraint in place, so the table is copied into one whose CHECK also allows it. Every row,
-- its seq and its deletion mark are kept unchanged, so the PC's sync cursor stays valid.
CREATE TABLE entries_new (
    id                TEXT    PRIMARY KEY,
    user_email        TEXT    NOT NULL,
    kind              TEXT    NOT NULL CHECK (kind IN ('morning', 'session', 'strength')),
    entry_date        TEXT    NOT NULL,
    submitted_at_utc  TEXT    NOT NULL,
    utc_offset_min    INTEGER NOT NULL,
    received_at_utc   TEXT    NOT NULL,
    questions_version INTEGER NOT NULL,
    answers           TEXT    NOT NULL,
    deleted_at_utc    TEXT,
    seq               INTEGER NOT NULL UNIQUE
);

INSERT INTO entries_new (id, user_email, kind, entry_date, submitted_at_utc, utc_offset_min,
                         received_at_utc, questions_version, answers, deleted_at_utc, seq)
SELECT id, user_email, kind, entry_date, submitted_at_utc, utc_offset_min, received_at_utc,
       questions_version, answers, deleted_at_utc, seq
FROM entries;

DROP TABLE entries;
ALTER TABLE entries_new RENAME TO entries;

CREATE INDEX entries_user_seq ON entries (user_email, seq);
CREATE INDEX entries_user_date ON entries (user_email, entry_date);
