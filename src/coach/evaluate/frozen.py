"""The evaluation record, ``evaluation.sqlite`` in the local database folder (M12, D84).

It keeps what must not move once shown (M12's note, section 10; M11's note, version 2, section 10):
- `EVAL_FROM`, the first time `coach referee evaluate` finds it;
- each finished stretch of `coach referee evaluate`: its readings and counts;
- each finished stretch of `coach model compare`: its figures and verdict.

A stretch is stored by the first run that shows it, if nothing is stored for it under the same
note version, and is shown as stored from then on. Append-only, like ``referee.sqlite``: triggers
refuse any change or deletion. Backed up to the OneDrive backup folder after each write.
`coach update` neither reads nor writes it. Single days, the checks from data and the illness
and injury counts are never stored here.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from coach.storage.sqlite_backup import backup_sqlite

TABLES = ("eval_from", "referee_stretches", "model_stretches")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS eval_from (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    eval_from    TEXT    NOT NULL,
    first_answer TEXT    NOT NULL,
    note_version INTEGER NOT NULL,
    stored_at    TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS referee_stretches (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    note_version INTEGER NOT NULL,
    stretch      INTEGER NOT NULL,
    first_day    TEXT    NOT NULL,
    last_day     TEXT    NOT NULL,
    figures      TEXT    NOT NULL,
    stored_at    TEXT    NOT NULL,
    UNIQUE (note_version, stretch)
);
CREATE TABLE IF NOT EXISTS model_stretches (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    note_version INTEGER NOT NULL,
    target       TEXT    NOT NULL,
    window_no    INTEGER NOT NULL,
    comparison   INTEGER NOT NULL,
    stretch      INTEGER NOT NULL,
    first_week   TEXT    NOT NULL,
    last_week    TEXT    NOT NULL,
    figures      TEXT    NOT NULL,
    stored_at    TEXT    NOT NULL,
    UNIQUE (note_version, target, window_no, comparison, stretch)
);
""" + "".join(
    f"""
CREATE TRIGGER IF NOT EXISTS {table}_no_{action} BEFORE {action.upper()} ON {table}
BEGIN SELECT RAISE(ABORT, 'the evaluation record is append-only'); END;"""
    for table in TABLES
    for action in ("update", "delete")
)


def _json(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class Stored:
    """A stored finished stretch: its figures as first shown, and when they were stored."""

    figures: dict
    stored_at: str

    @property
    def stored_on(self) -> date:
        return date.fromisoformat(self.stored_at[:10])


class EvaluationStore:
    """`backup_path`: where each write is copied (the OneDrive backup folder); None: no copy."""

    def __init__(self, path: Path, backup_path: Path | None = None):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.backup_path = backup_path
        self._conn = sqlite3.connect(path)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> EvaluationStore:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def backup_to(self, dest: Path) -> None:
        backup_sqlite(self._conn, dest)

    def _insert(self, sql: str, values: tuple) -> None:
        with self._conn:
            self._conn.execute(sql, values)
        if self.backup_path is not None:
            self.backup_to(self.backup_path)

    # --- EVAL_FROM (M12's note, section 5) ----------------------------------------------------

    def eval_from(self) -> date | None:
        """The first stored `EVAL_FROM`: later rows, if any, never move it."""
        row = self._conn.execute("SELECT eval_from FROM eval_from ORDER BY id LIMIT 1").fetchone()
        return date.fromisoformat(row[0]) if row else None

    def add_eval_from(
        self, eval_from: date, first_answer: date, note_version: int, stored_at: str
    ) -> None:
        if self.eval_from() is not None:
            raise ValueError("EVAL_FROM is stored once")
        self._insert(
            "INSERT INTO eval_from (eval_from, first_answer, note_version, stored_at) "
            "VALUES (?, ?, ?, ?)",
            (eval_from.isoformat(), first_answer.isoformat(), note_version, stored_at),
        )

    # --- finished stretches of `coach referee evaluate` ---------------------------------------

    def referee_stretch(self, note_version: int, stretch: int) -> Stored | None:
        row = self._conn.execute(
            "SELECT figures, stored_at FROM referee_stretches WHERE note_version = ? "
            "AND stretch = ?",
            (note_version, stretch),
        ).fetchone()
        return Stored(json.loads(row[0]), row[1]) if row else None

    def add_referee_stretch(
        self,
        note_version: int,
        stretch: int,
        first_day: date,
        last_day: date,
        figures: dict,
        stored_at: str,
    ) -> None:
        self._insert(
            "INSERT INTO referee_stretches (note_version, stretch, first_day, last_day, figures, "
            "stored_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                note_version,
                stretch,
                first_day.isoformat(),
                last_day.isoformat(),
                _json(figures),
                stored_at,
            ),
        )

    # --- finished stretches of `coach model compare` ------------------------------------------

    def model_stretch(
        self, note_version: int, target: str, window: int, comparison: int, stretch: int
    ) -> Stored | None:
        row = self._conn.execute(
            "SELECT figures, stored_at FROM model_stretches WHERE note_version = ? AND target = ? "
            "AND window_no = ? AND comparison = ? AND stretch = ?",
            (note_version, target, window, comparison, stretch),
        ).fetchone()
        return Stored(json.loads(row[0]), row[1]) if row else None

    def add_model_stretch(
        self,
        note_version: int,
        target: str,
        window: int,
        comparison: int,
        stretch: int,
        first_week: date,
        last_week: date,
        figures: dict,
        stored_at: str,
    ) -> None:
        self._insert(
            "INSERT INTO model_stretches (note_version, target, window_no, comparison, stretch, "
            "first_week, last_week, figures, stored_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                note_version,
                target,
                window,
                comparison,
                stretch,
                first_week.isoformat(),
                last_week.isoformat(),
                _json(figures),
                stored_at,
            ),
        )

    def counts(self) -> dict[str, int]:
        """Rows per table, for tests and the first run's summary."""
        return {
            table: self._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in TABLES
        }
