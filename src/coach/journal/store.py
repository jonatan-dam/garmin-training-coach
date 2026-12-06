"""Local journal database (``journal.sqlite`` in the db folder, D7).

One row per entry id, from any source (``app`` or ``forms``). App entries carry the Worker's
change counter ``seq``: an entry is replaced only by a version with a higher ``seq`` (e.g. its
deletion), so re-syncing is idempotent. Deleted entries are kept as tombstones.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from coach.storage.sqlite_backup import backup_sqlite

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    id                TEXT PRIMARY KEY,
    source            TEXT    NOT NULL,
    kind              TEXT    NOT NULL,
    entry_date        TEXT    NOT NULL,
    submitted_at_utc  TEXT    NOT NULL,
    utc_offset_min    INTEGER,
    questions_version INTEGER NOT NULL,
    answers           TEXT    NOT NULL,
    deleted_at_utc    TEXT,
    seq               INTEGER,
    raw_path          TEXT
);
CREATE TABLE IF NOT EXISTS sync_state (
    source TEXT PRIMARY KEY,
    cursor INTEGER NOT NULL
);
"""

_COLUMNS = (
    "id",
    "source",
    "kind",
    "entry_date",
    "submitted_at_utc",
    "utc_offset_min",
    "questions_version",
    "answers",
    "deleted_at_utc",
    "seq",
    "raw_path",
)


@dataclass(frozen=True)
class Entry:
    id: str
    source: str
    kind: str
    entry_date: str
    submitted_at_utc: str
    utc_offset_min: int | None
    questions_version: int
    answers: dict
    deleted_at_utc: str | None
    seq: int | None
    raw_path: str | None


class JournalStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._conn = sqlite3.connect(path)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> JournalStore:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def cursor(self, source: str) -> int:
        row = self._conn.execute(
            "SELECT cursor FROM sync_state WHERE source = ?", (source,)
        ).fetchone()
        return row[0] if row else 0

    def apply(self, entries: list[Entry], source: str, new_cursor: int) -> int:
        """Upsert entries and advance the cursor in one transaction. Returns rows changed."""
        changed = 0
        with self._conn:
            for e in entries:
                cur = self._conn.execute(
                    f"INSERT INTO entries ({', '.join(_COLUMNS)}) "
                    f"VALUES ({', '.join('?' * len(_COLUMNS))}) "
                    "ON CONFLICT(id) DO UPDATE SET "
                    + ", ".join(f"{c} = excluded.{c}" for c in _COLUMNS[1:])
                    + " WHERE entries.seq IS NULL OR excluded.seq > entries.seq",
                    (
                        e.id,
                        e.source,
                        e.kind,
                        e.entry_date,
                        e.submitted_at_utc,
                        e.utc_offset_min,
                        e.questions_version,
                        json.dumps(e.answers, sort_keys=True, ensure_ascii=False),
                        e.deleted_at_utc,
                        e.seq,
                        e.raw_path,
                    ),
                )
                changed += cur.rowcount
            self._conn.execute(
                "INSERT INTO sync_state (source, cursor) VALUES (?, ?) "
                "ON CONFLICT(source) DO UPDATE SET cursor = excluded.cursor",
                (source, new_cursor),
            )
        return changed

    def entries(self) -> list[Entry]:
        rows = self._conn.execute(f"SELECT {', '.join(_COLUMNS)} FROM entries ORDER BY id")
        return [
            Entry(**{**dict(zip(_COLUMNS, row, strict=True)), "answers": json.loads(row[7])})
            for row in rows
        ]

    def backup_to(self, dest: Path) -> None:
        backup_sqlite(self._conn, dest)
