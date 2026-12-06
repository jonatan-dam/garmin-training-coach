"""The strength planner's record, ``strength.sqlite`` in the local database folder (M15 scope 9,
D105).

Append-only, like the referee's: every plan as made (its inputs, settings, `PLANNER_VERSION`,
and the rules file's version and SHA-256), each publish, a copy of each version of the rules
file and tables the first time a plan uses it, dated notes, reviews, and the switch. Triggers
refuse any change or deletion. It is backed up to OneDrive with the journal.

Plans are stored only once the switch is live (`[strength] mode = live`): practice stores
nothing (D106).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from coach.storage.sqlite_backup import backup_sqlite

TABLES = ("rules_versions", "plans", "published", "notes", "reviews", "switches")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS rules_versions (
    sha256      TEXT PRIMARY KEY,
    version     INTEGER NOT NULL,
    rules_date  TEXT    NOT NULL,
    recorded_at TEXT    NOT NULL,
    files       TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS plans (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    made_at         TEXT    NOT NULL,
    as_of           TEXT    NOT NULL,
    planner_version INTEGER NOT NULL,
    rules_sha256    TEXT    NOT NULL REFERENCES rules_versions (sha256),
    rules_version   INTEGER NOT NULL,
    settings        TEXT    NOT NULL,
    inputs          TEXT    NOT NULL,
    plan            TEXT    NOT NULL,
    fingerprint     TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS published (
    plan_id      INTEGER NOT NULL REFERENCES plans (id),
    published_at TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS notes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    noted_at     TEXT NOT NULL,
    text         TEXT NOT NULL,
    settings     TEXT NOT NULL,
    rules_sha256 TEXT
);
CREATE TABLE IF NOT EXISTS reviews (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    done_at     TEXT NOT NULL,
    period_from TEXT NOT NULL,
    period_to   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS switches (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    recorded_at TEXT NOT NULL,
    mode        TEXT NOT NULL,
    switch_date TEXT NOT NULL
);
""" + "".join(
    f"""
CREATE TRIGGER IF NOT EXISTS {table}_no_{action} BEFORE {action.upper()} ON {table}
BEGIN SELECT RAISE(ABORT, 'the strength record is append-only'); END;"""
    for table in TABLES
    for action in ("update", "delete")
)


def _json(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def fingerprint(planner_version: int, rules_sha: str, settings: dict, inputs: dict) -> str:
    """Two plans with the same planner, rules, settings and inputs are the same plan."""
    return hashlib.sha256(
        _json([planner_version, rules_sha, settings, inputs]).encode()
    ).hexdigest()


def plan_ref(print_: str) -> str:
    """The short reference a strength entry carries to the plan it followed."""
    return print_[:20]


@dataclass(frozen=True)
class StoredPlan:
    id: int
    made_at: str
    as_of: str
    planner_version: int
    rules_sha256: str
    rules_version: int
    settings: dict
    inputs: dict
    plan: dict
    fingerprint: str

    @property
    def ref(self) -> str:
        return plan_ref(self.fingerprint)


class StrengthStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._conn = sqlite3.connect(path)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> StrengthStore:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def backup_to(self, dest: Path) -> None:
        backup_sqlite(self._conn, dest)

    # --- rules versions -----------------------------------------------------------------------

    def add_rules(self, sha256: str, version: int, rules_date: str, files: dict, at: str) -> bool:
        """Keep a copy of a rules version the first time a plan uses it. Returns whether new."""
        with self._conn:
            cursor = self._conn.execute(
                "INSERT OR IGNORE INTO rules_versions (sha256, version, rules_date, recorded_at, "
                "files) VALUES (?, ?, ?, ?, ?)",
                (sha256, version, rules_date, at, _json(files)),
            )
        return cursor.rowcount == 1

    def rules_files(self, sha256: str) -> dict | None:
        row = self._conn.execute(
            "SELECT files FROM rules_versions WHERE sha256 = ?", (sha256,)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def rules_versions(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT sha256, version, rules_date, recorded_at FROM rules_versions ORDER BY "
            "recorded_at"
        )
        return [
            {"sha256": r[0], "version": r[1], "rules_date": r[2], "recorded_at": r[3]} for r in rows
        ]

    # --- plans --------------------------------------------------------------------------------

    def add_plan(
        self,
        made_at: str,
        as_of: str,
        planner_version: int,
        rules_sha: str,
        rules_version: int,
        settings: dict,
        inputs: dict,
        plan: dict,
    ) -> tuple[int, bool]:
        """Store a plan unless the latest has the same fingerprint. Returns (id, new)."""
        print_ = fingerprint(planner_version, rules_sha, settings, inputs)
        latest = self._conn.execute(
            "SELECT id, fingerprint FROM plans ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if latest and latest[1] == print_:
            return latest[0], False
        with self._conn:
            cursor = self._conn.execute(
                "INSERT INTO plans (made_at, as_of, planner_version, rules_sha256, rules_version, "
                "settings, inputs, plan, fingerprint) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    made_at,
                    as_of,
                    planner_version,
                    rules_sha,
                    rules_version,
                    _json(settings),
                    _json(inputs),
                    _json(plan),
                    print_,
                ),
            )
        return cursor.lastrowid, True

    def plans(self) -> list[StoredPlan]:
        rows = self._conn.execute(
            "SELECT id, made_at, as_of, planner_version, rules_sha256, rules_version, settings, "
            "inputs, plan, fingerprint FROM plans ORDER BY id"
        )
        return [
            StoredPlan(
                r[0],
                r[1],
                r[2],
                r[3],
                r[4],
                r[5],
                json.loads(r[6]),
                json.loads(r[7]),
                json.loads(r[8]),
                r[9],
            )
            for r in rows
        ]

    def latest_plan(self) -> StoredPlan | None:
        found = self.plans()
        return found[-1] if found else None

    def add_published(self, plan_id: int, published_at: str) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO published (plan_id, published_at) VALUES (?, ?)",
                (plan_id, published_at),
            )

    def published(self) -> dict[int, str]:
        rows = self._conn.execute(
            "SELECT plan_id, MIN(published_at) FROM published GROUP BY plan_id"
        )
        return dict(rows.fetchall())

    # --- notes, reviews, the switch -----------------------------------------------------------

    def add_note(self, noted_at: str, text: str, settings: dict, rules_sha: str | None) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO notes (noted_at, text, settings, rules_sha256) VALUES (?, ?, ?, ?)",
                (noted_at, text, _json(settings), rules_sha),
            )

    def notes(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT noted_at, text, settings, rules_sha256 FROM notes ORDER BY id"
        )
        return [
            {"noted_at": r[0], "text": r[1], "settings": json.loads(r[2]), "rules_sha256": r[3]}
            for r in rows
        ]

    def add_review(self, done_at: str, period_from: date, period_to: date) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO reviews (done_at, period_from, period_to) VALUES (?, ?, ?)",
                (done_at, period_from.isoformat(), period_to.isoformat()),
            )

    def reviews(self) -> list[dict]:
        rows = self._conn.execute("SELECT done_at, period_from, period_to FROM reviews ORDER BY id")
        return [{"done_at": r[0], "period_from": r[1], "period_to": r[2]} for r in rows]

    def add_switch(self, recorded_at: str, mode: str, switch_date: str) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO switches (recorded_at, mode, switch_date) VALUES (?, ?, ?)",
                (recorded_at, mode, switch_date),
            )

    def switch_date(self) -> str | None:
        """The day `live` was first set, as recorded."""
        row = self._conn.execute(
            "SELECT switch_date FROM switches WHERE mode = 'live' ORDER BY id LIMIT 1"
        ).fetchone()
        return row[0] if row else None

    def micro_start(self) -> str | None:
        """The first day live micro-sessions were offered (D109), as recorded: a row of mode
        `micro`, so the table needs no new column."""
        row = self._conn.execute(
            "SELECT switch_date FROM switches WHERE mode = 'micro' ORDER BY id LIMIT 1"
        ).fetchone()
        return row[0] if row else None

    # --- the note gate ------------------------------------------------------------------------

    def needs_note(self, rules_sha: str, settings: dict) -> bool:
        """D105: a changed rules file, table or setting makes no new plan until it has a note.
        True when the latest plan used other rules or settings and no note came after it."""
        latest = self.latest_plan()
        if latest is None:
            return False
        if latest.rules_sha256 == rules_sha and latest.settings == settings:
            return False
        made = datetime.fromisoformat(latest.made_at)
        return not any(datetime.fromisoformat(n["noted_at"]) >= made for n in self.notes())
