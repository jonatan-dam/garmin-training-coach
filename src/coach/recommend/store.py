"""The referee's record, ``referee.sqlite`` in the local database folder (M9 scope item 7, D62).

Append-only: every card as made (its facts, settings and rules version), each time it was shown
with a check-in, each publish, Garmin's phase changes, dated notes on settings changes, and the
reviews done. Triggers refuse any change or deletion, so M12 judges what the user actually saw.
It is backed up to OneDrive with the journal. `coach rebuild` writes ``referee.parquet`` from it
(`referee_table`) and never makes a card.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from coach.recommend import card as cards
from coach.recommend import rules
from coach.recommend.facts import RecordView
from coach.recommend.settings import RefereeSettings
from coach.storage.sqlite_backup import backup_sqlite

TABLES = ("cards", "shown", "published", "phases", "notes", "reviews")
PHASES = ("base", "build", "peak", "taper")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cards (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    card_date     TEXT    NOT NULL,
    made_at       TEXT    NOT NULL,
    rules_version INTEGER NOT NULL,
    settings      TEXT    NOT NULL,
    facts         TEXT    NOT NULL,
    plan          TEXT    NOT NULL,
    fingerprint   TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS shown (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id        INTEGER NOT NULL REFERENCES cards (id),
    shown_at       TEXT    NOT NULL,
    place          TEXT    NOT NULL,
    check_in_entry TEXT,
    check_in       TEXT,
    resolved       TEXT    NOT NULL,
    recorded_at    TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS published (
    card_id      INTEGER NOT NULL REFERENCES cards (id),
    published_at TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS phases (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    phase          TEXT NOT NULL,
    effective_date TEXT NOT NULL,
    recorded_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notes (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    noted_at TEXT NOT NULL,
    text     TEXT NOT NULL,
    settings TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    done_at     TEXT NOT NULL,
    period_from TEXT NOT NULL,
    period_to   TEXT NOT NULL
);
""" + "".join(
    f"""
CREATE TRIGGER IF NOT EXISTS {table}_no_{action} BEFORE {action.upper()} ON {table}
BEGIN SELECT RAISE(ABORT, 'the referee record is append-only'); END;"""
    for table in TABLES
    for action in ("update", "delete")
)

PLACE_CLI, PLACE_PHONE = "cli", "phone"


def _json(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def fingerprint(rules_version: int, settings: dict, facts: dict) -> str:
    """Two cards with the same rules, settings and facts are the same card, whenever made."""
    stable = {k: v for k, v in facts.items() if k != "made_at"}
    return hashlib.sha256(_json([rules_version, settings, stable]).encode()).hexdigest()


@dataclass(frozen=True)
class Card:
    id: int
    card_date: str
    made_at: str
    rules_version: int
    settings: dict
    facts: dict
    plan: dict


@dataclass(frozen=True)
class Shown:
    id: int
    card_id: int
    shown_at: str
    place: str
    check_in_entry: str | None
    check_in: dict | None
    resolved: dict


@dataclass(frozen=True)
class OfRecord:
    """The card that counts for a date: the first one shown with that day's check-in, otherwise
    the last one made by the end of the date, resolved without a check-in."""

    card: Card
    resolved: dict
    check_in: dict | None
    shown: Shown | None


class RefereeStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._conn = sqlite3.connect(path)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> RefereeStore:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def backup_to(self, dest: Path) -> None:
        backup_sqlite(self._conn, dest)

    # --- cards --------------------------------------------------------------------------------

    def add_card(self, plan: dict, facts: dict, settings: dict) -> tuple[int, bool]:
        """Store a card unless the latest one for its date has the same rules, settings and
        facts. Returns its id and whether it is new."""
        version = plan["rules_version"]
        print_ = fingerprint(version, settings, facts)
        latest = self._conn.execute(
            "SELECT id, fingerprint FROM cards WHERE card_date = ? ORDER BY id DESC LIMIT 1",
            (plan["date"],),
        ).fetchone()
        if latest and latest[1] == print_:
            return latest[0], False
        with self._conn:
            cursor = self._conn.execute(
                "INSERT INTO cards (card_date, made_at, rules_version, settings, facts, plan, "
                "fingerprint) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    plan["date"],
                    plan["made_at"],
                    version,
                    _json(settings),
                    _json(facts),
                    _json(plan),
                    print_,
                ),
            )
        return cursor.lastrowid, True

    def cards(self) -> list[Card]:
        rows = self._conn.execute(
            "SELECT id, card_date, made_at, rules_version, settings, facts, plan FROM cards "
            "ORDER BY id"
        )
        return [
            Card(r[0], r[1], r[2], r[3], json.loads(r[4]), json.loads(r[5]), json.loads(r[6]))
            for r in rows
        ]

    def card(self, card_id: int) -> Card:
        return next(c for c in self.cards() if c.id == card_id)

    # --- shown, published ---------------------------------------------------------------------

    def add_shown(
        self,
        card_id: int,
        shown_at: str,
        place: str,
        entry_id: str | None,
        answers: dict | None,
        resolved: dict,
        recorded_at: str,
    ) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO shown (card_id, shown_at, place, check_in_entry, check_in, resolved, "
                "recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    card_id,
                    shown_at,
                    place,
                    entry_id,
                    None if answers is None else _json(answers),
                    _json(resolved),
                    recorded_at,
                ),
            )

    def shown(self) -> list[Shown]:
        rows = self._conn.execute(
            "SELECT id, card_id, shown_at, place, check_in_entry, check_in, resolved FROM shown "
            "ORDER BY id"
        )
        return [
            Shown(
                r[0], r[1], r[2], r[3], r[4], json.loads(r[5]) if r[5] else None, json.loads(r[6])
            )
            for r in rows
        ]

    def add_published(self, card_ids: list[int], published_at: str) -> None:
        with self._conn:
            self._conn.executemany(
                "INSERT INTO published (card_id, published_at) VALUES (?, ?)",
                [(card_id, published_at) for card_id in card_ids],
            )

    def published(self) -> dict[int, str]:
        """Card id → when it was first published."""
        rows = self._conn.execute(
            "SELECT card_id, MIN(published_at) FROM published GROUP BY card_id"
        )
        return dict(rows.fetchall())

    # --- phases, notes, reviews ---------------------------------------------------------------

    def add_phase(self, phase: str, effective: date, recorded_at: str) -> None:
        if phase not in PHASES:
            raise ValueError(f"phase must be one of {', '.join(PHASES)}")
        with self._conn:
            self._conn.execute(
                "INSERT INTO phases (phase, effective_date, recorded_at) VALUES (?, ?, ?)",
                (phase, effective.isoformat(), recorded_at),
            )

    def phases(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT phase, effective_date, recorded_at FROM phases ORDER BY id"
        )
        return [{"phase": r[0], "effective_date": r[1], "recorded_at": r[2]} for r in rows]

    def add_note(self, noted_at: str, text: str, settings: dict) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO notes (noted_at, text, settings) VALUES (?, ?, ?)",
                (noted_at, text, _json(settings)),
            )

    def notes(self) -> list[dict]:
        rows = self._conn.execute("SELECT noted_at, text, settings FROM notes ORDER BY id")
        return [{"noted_at": r[0], "text": r[1], "settings": json.loads(r[2])} for r in rows]

    def add_review(self, done_at: str, period_from: date, period_to: date) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO reviews (done_at, period_from, period_to) VALUES (?, ?, ?)",
                (done_at, period_from.isoformat(), period_to.isoformat()),
            )

    def reviews(self) -> list[dict]:
        rows = self._conn.execute("SELECT done_at, period_from, period_to FROM reviews ORDER BY id")
        return [{"done_at": r[0], "period_from": r[1], "period_to": r[2]} for r in rows]

    # --- reading the record -------------------------------------------------------------------

    def of_record(self, as_of: datetime | None = None) -> dict[str, OfRecord]:
        """Card date → the card that counts for it, from what was recorded by `as_of`."""
        limit = pd.Timestamp(as_of) if as_of is not None else None
        made = [c for c in self.cards() if limit is None or pd.Timestamp(c.made_at) <= limit]
        by_id = {c.id: c for c in made}
        shown = [
            s
            for s in self.shown()
            if s.check_in is not None
            and s.card_id in by_id
            and (limit is None or pd.Timestamp(s.shown_at) <= limit)
        ]
        out: dict[str, OfRecord] = {}
        for found in sorted(shown, key=lambda s: (pd.Timestamp(s.shown_at), s.id)):
            card = by_id[found.card_id]
            if card.card_date not in out:
                out[card.card_date] = OfRecord(card, found.resolved, found.check_in, found)
        by_date: dict[str, list[Card]] = {}
        for card in made:
            by_date.setdefault(card.card_date, []).append(card)
        for day, same_date in by_date.items():
            if day in out:
                continue
            end = pd.Timestamp(date.fromisoformat(day) + timedelta(days=1))
            in_time = [c for c in same_date if pd.Timestamp(c.made_at).tz_localize(None) < end]
            chosen = max(in_time or same_date, key=lambda c: c.id)
            out[day] = OfRecord(chosen, cards.resolve(chosen.plan, None), None, None)
        return dict(sorted(out.items()))

    def record_view(self, made_at: datetime, card_date: date) -> RecordView:
        """What a card for `card_date` made at `made_at` may know of the record: only what was
        recorded by then, and only cards of earlier dates (no look-ahead). So making the same
        card twice gives the same facts."""
        limit = pd.Timestamp(made_at)
        before = card_date.isoformat()
        records = {d: r for d, r in self.of_record(made_at).items() if d < before}
        made = [
            c for c in self.cards() if pd.Timestamp(c.made_at) <= limit and c.card_date < before
        ]
        reviews = [r for r in self.reviews() if pd.Timestamp(r["done_at"]) <= limit]
        return RecordView(
            phases=self.phases(),
            changed_by_date={day: cards.changed(r.resolved) for day, r in records.items()},
            first_card=min((c.card_date for c in made), default=None),
            last_review=pd.Timestamp(reviews[-1]["done_at"]).date().isoformat()
            if reviews
            else None,
        )


# --- referee.parquet --------------------------------------------------------------------------

REFEREE_COLUMNS = {
    "date": "datetime64[us]",
    "card_id": "Int64",
    "made_at": "string",
    "rules_version": "Int64",
    "check_in": "boolean",
    "shown_on": "string",  # phone / cli / null (resolved without a check-in)
    "published": "boolean",
    "phase": "string",
    "base_steps": "Int64",
    "causes": "string",  # the causes that added steps, comma-separated
    "running_outcome": "string",
    "running_changed": "boolean",
    "strength_none": "boolean",
    "strength_steps": "Int64",
    # The planner's rung (0–4), from rules version 3 (M15, D106); null before it and on none.
    "strength_rung": "Int64",
    "changed": "boolean",
    "hill_suggestion": "boolean",
    "climb_so_far_m": "float64",
    "climb_target_m": "float64",
    "yesterday_training": "string",
    "plan": "string",  # JSON
    "resolved": "string",  # JSON
    # The newest card made for the date (JSON), which the phone and the PC's Today page show.
    "latest_plan": "string",
}


def _causes(card: Card, resolved: dict) -> list[str]:
    settings = RefereeSettings.from_dict(card.settings)
    found = []
    phase = rules.phase(card.facts, settings)
    if phase.steps:
        found.append("phase")
    named = (
        ("running_up", rules.running_up),
        ("watch", rules.watch),
        ("check_ins", rules.check_in_stretch),
    )
    for name, rule in named:
        if rule(card.facts, settings).status == "fires":
            found.append(name)
    parts = resolved["strength"]["parts"]
    if any(p.startswith("your check-in: an injury") for p in parts):
        found.append("injury")
    if any(p.startswith("your check-in:") and "injury" not in p for p in parts):
        found.append("check_in")
    return found


def referee_table(store: RefereeStore) -> pd.DataFrame:
    """One row per card date: the card of record, with what it said and why."""
    published = store.published()
    latest: dict[str, Card] = {}
    for found in store.cards():  # in the order made
        latest[found.card_date] = found
    rows = []
    for day, record in store.of_record().items():
        card, resolved = record.card, record.resolved
        settings = RefereeSettings.from_dict(card.settings)
        climb = rules.climb(card.facts, settings)
        outcome = resolved["running"]["outcome"]
        strength = resolved["strength"]
        rows.append(
            {
                "date": pd.Timestamp(day),
                "card_id": card.id,
                "made_at": card.made_at,
                "rules_version": card.rules_version,
                "check_in": record.check_in is not None,
                "shown_on": record.shown.place if record.shown else None,
                "published": card.id in published,
                "phase": rules.phase(card.facts, settings).name,
                "base_steps": card.plan["strength"]["base"],
                "causes": ",".join(_causes(card, resolved)) or None,
                "running_outcome": outcome,
                "running_changed": outcome in cards.CHANGED_RUNNING,
                "strength_none": strength["none"],
                "strength_steps": strength["steps"],
                "strength_rung": strength.get("rung"),
                "changed": cards.changed(resolved),
                "hill_suggestion": outcome in cards.SUGGEST_HILLS
                and climb.target is not None
                and climb.behind,
                "climb_so_far_m": climb.so_far,
                "climb_target_m": climb.target,
                "yesterday_training": (record.check_in or {}).get("yesterday_training"),
                "plan": _json(card.plan),
                "resolved": _json(resolved),
                "latest_plan": _json(latest[day].plan),
            }
        )
    return pd.DataFrame(rows, columns=list(REFEREE_COLUMNS)).astype(REFEREE_COLUMNS)
