"""The strength log (M15 scope 8, D103): the `strength` journal entry, its checks, and
``strength_log.parquet``.

A session is one journal entry of kind ``strength``. The phone queues it like every entry, the
Worker checks it (journal_app/src/strength_entry.js holds the same rules), and `coach journal
sync` brings it into ``journal.sqlite``. `coach rebuild` writes one row per set.

The entry's answers (format 1)::

    {"format": 1, "plan": "<plan id>", "session": "A", "mode": "live" | "card",
     "rung": 0..4, "steps": 0.., "parts": ["<why>", ...], "leg": "yes" | "no",
     "started_at": "<UTC>",
     "lifts": [{"lift": "<name>", "tier": 1..3, "rung": 0..4, "target": "easy" | ...,
                "kg": 100.0, "reps": 5, "range": [10, 12], "goal": 4, "cap": 5,
                "warm_up": "usual" | "heavy" | "none", "ended": "done" | "pain" | ...,
                "sets": [{"kind": "rm" | "follow" | "range" | "extra", "kg": 100.0,
                          "reps": 5, "letter": "middle", "rest_s": 140, "at": "<UTC>",
                          "form": true, "left4": true, "draining": true,
                          "slipping": true, "too_hard": true, "past": true}]}]}

A tap that was not made is left out rather than sent as false. Body weight is never in it: a
bodyweight lift logs only the added load (D52).

An office micro-session (D109) is a `strength` entry of type `micro`, so the entry kinds and the
database stay as they are::

    {"format": 1, "type": "micro", "plan": "<plan id>", "mode": "live" | "card",
     "rung": 0..4, "steps": 0.., "parts": [...], "leg": "yes" | "no", "started_at": "<UTC>",
     "items": [{"item": "<name>", "kind": "practice" | "add" | "move" | "mobility",
                "lift": "<a lift of lifts.csv>", "region": "lower" | "upper" | "other",
                "kg": 20.0, "reps": 6, "range": [8, 12], "goal": 2, "warm_ups": 2,
                "minutes": 3, "speed": "fast" | "usual" | "slow",
                "ended": "done" | "harder" | "time" | "skipped",
                "sets": [{"kg": 20.0, "reps": 6, "letter": "easy"}]}]}

`started_at` is the countdown's start; the save (the entry's submission) is the last tap.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

import pandas as pd

from coach.strength.rules_file import LETTERS

FORMAT = 1
KIND = "strength"
MODES = ("live", "card")
SET_KINDS = ("rm", "follow", "range", "extra")
ENDINGS = ("done", "pain", "skipped", "session_end")
WARM_UPS = ("usual", "heavy", "none")
TAPS = ("form", "left4", "draining", "slipping", "too_hard", "past")
MAX_LIFTS = 12
MAX_SETS = 40
MAX_NAME = 60
MAX_PLAN = 80
MAX_PARTS = 12
MAX_PART = 300
MAX_KG = 1000.0
MAX_REPS = 100
MAX_REST_S = 3 * 3600
UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,3})?Z$")
# D109: the micro-session entry.
MICRO = "micro"
MICRO_KINDS = ("practice", "add", "move", "mobility")
MICRO_ENDINGS = ("done", "harder", "time", "skipped")
SPEEDS = ("fast", "usual", "slow")
REGIONS = ("lower", "upper", "other")
MAX_MICRO_ITEMS = 4
MAX_MICRO_SETS = 10
MAX_MICRO_MINUTES = 10


# --- the entry's checks -----------------------------------------------------------------------


def _whole(value, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _kg(value) -> bool:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    return math.isfinite(value) and 0 <= value <= MAX_KG


def _keys(found: dict, allowed: set[str], where: str, problems: list[str]) -> None:
    for key in sorted(set(found) - allowed):
        problems.append(f"{where}: unknown field '{key}'")


def _check_set(item, where: str, problems: list[str]) -> None:
    if not isinstance(item, dict):
        problems.append(f"{where}: not an object")
        return
    _keys(item, {"kind", "kg", "reps", "letter", "rest_s", "at", *TAPS}, where, problems)
    if item.get("kind") not in SET_KINDS:
        problems.append(f"{where}.kind: not one of {', '.join(SET_KINDS)}")
    if "kg" in item and item["kg"] is not None and not _kg(item["kg"]):
        problems.append(f"{where}.kg: not a weight from 0 to {MAX_KG:g}")
    if not _whole(item.get("reps"), 0, MAX_REPS):
        problems.append(f"{where}.reps: not an integer 0–{MAX_REPS}")
    if item.get("letter") not in LETTERS:
        problems.append(f"{where}.letter: not one of {', '.join(LETTERS)}")
    if (
        "rest_s" in item
        and item["rest_s"] is not None
        and not _whole(item["rest_s"], 0, MAX_REST_S)
    ):
        problems.append(f"{where}.rest_s: not an integer 0–{MAX_REST_S}")
    if "at" in item and not (isinstance(item["at"], str) and UTC.match(item["at"])):
        problems.append(f"{where}.at: not an ISO 8601 UTC timestamp")
    for tap in TAPS:
        if tap in item and item[tap] is not True:
            problems.append(f"{where}.{tap}: only true is sent")


def _check_lift(item, where: str, problems: list[str]) -> None:
    if not isinstance(item, dict):
        problems.append(f"{where}: not an object")
        return
    allowed = {"lift", "tier", "rung", "target", "kg", "reps", "range", "goal", "cap"}
    allowed |= {"warm_up", "ended", "sets"}
    _keys(item, allowed, where, problems)
    name = item.get("lift")
    if not isinstance(name, str) or not 0 < len(name) <= MAX_NAME:
        problems.append(f"{where}.lift: not a name of 1 to {MAX_NAME} characters")
    if not _whole(item.get("tier"), 1, 3):
        problems.append(f"{where}.tier: not 1, 2 or 3")
    if not _whole(item.get("rung"), 0, 4):
        problems.append(f"{where}.rung: not an integer 0–4")
    if "target" in item and item["target"] is not None and item["target"] not in LETTERS:
        problems.append(f"{where}.target: not one of {', '.join(LETTERS)}")
    if "kg" in item and item["kg"] is not None and not _kg(item["kg"]):
        problems.append(f"{where}.kg: not a weight from 0 to {MAX_KG:g}")
    for key in ("reps", "goal", "cap"):
        if key in item and item[key] is not None and not _whole(item[key], 0, MAX_REPS):
            problems.append(f"{where}.{key}: not an integer 0–{MAX_REPS}")
    if "range" in item and item["range"] is not None:
        span = item["range"]
        ok = isinstance(span, list) and len(span) == 2 and all(_whole(v, 1, MAX_REPS) for v in span)
        if not ok or span[0] >= span[1]:
            problems.append(f"{where}.range: not two rising integers")
    if item.get("warm_up") not in WARM_UPS:
        problems.append(f"{where}.warm_up: not one of {', '.join(WARM_UPS)}")
    if item.get("ended") not in ENDINGS:
        problems.append(f"{where}.ended: not one of {', '.join(ENDINGS)}")
    sets = item.get("sets")
    if not isinstance(sets, list) or len(sets) > MAX_SETS:
        problems.append(f"{where}.sets: not a list of at most {MAX_SETS}")
        return
    for index, found in enumerate(sets):
        _check_set(found, f"{where}.sets[{index}]", problems)


def _check_micro_set(item, where: str, problems: list[str]) -> None:
    if not isinstance(item, dict):
        problems.append(f"{where}: not an object")
        return
    _keys(item, {"kg", "reps", "letter", "at"}, where, problems)
    if "kg" in item and item["kg"] is not None and not _kg(item["kg"]):
        problems.append(f"{where}.kg: not a weight from 0 to {MAX_KG:g}")
    if not _whole(item.get("reps"), 0, MAX_REPS):
        problems.append(f"{where}.reps: not an integer 0–{MAX_REPS}")
    if item.get("letter") not in LETTERS:
        problems.append(f"{where}.letter: not one of {', '.join(LETTERS)}")
    if "at" in item and not (isinstance(item["at"], str) and UTC.match(item["at"])):
        problems.append(f"{where}.at: not an ISO 8601 UTC timestamp")


def _check_micro_item(item, where: str, problems: list[str]) -> None:
    if not isinstance(item, dict):
        problems.append(f"{where}: not an object")
        return
    allowed = {"item", "kind", "lift", "region", "kg", "reps", "range", "goal", "warm_ups"}
    allowed |= {"minutes", "speed", "ended", "sets"}
    _keys(item, allowed, where, problems)
    for key in ("item", "lift"):
        name = item.get(key)
        if (key == "item" or name is not None) and not (
            isinstance(name, str) and 0 < len(name) <= MAX_NAME
        ):
            problems.append(f"{where}.{key}: not a name of 1 to {MAX_NAME} characters")
    if item.get("kind") not in MICRO_KINDS:
        problems.append(f"{where}.kind: not one of {', '.join(MICRO_KINDS)}")
    if item.get("region") not in REGIONS:
        problems.append(f"{where}.region: not one of {', '.join(REGIONS)}")
    if "kg" in item and item["kg"] is not None and not _kg(item["kg"]):
        problems.append(f"{where}.kg: not a weight from 0 to {MAX_KG:g}")
    for key, high in (("reps", MAX_REPS), ("goal", MAX_MICRO_SETS), ("warm_ups", MAX_MICRO_SETS)):
        if key in item and item[key] is not None and not _whole(item[key], 0, high):
            problems.append(f"{where}.{key}: not an integer 0–{high}")
    if "minutes" in item and item["minutes"] is not None:
        if not _whole(item["minutes"], 1, MAX_MICRO_MINUTES):
            problems.append(f"{where}.minutes: not an integer 1–{MAX_MICRO_MINUTES}")
    if "range" in item and item["range"] is not None:
        span = item["range"]
        ok = isinstance(span, list) and len(span) == 2 and all(_whole(v, 1, MAX_REPS) for v in span)
        if not ok or span[0] >= span[1]:
            problems.append(f"{where}.range: not two rising integers")
    if "speed" in item and item["speed"] not in SPEEDS:
        problems.append(f"{where}.speed: not one of {', '.join(SPEEDS)}")
    if item.get("ended") not in MICRO_ENDINGS:
        problems.append(f"{where}.ended: not one of {', '.join(MICRO_ENDINGS)}")
    sets = item.get("sets")
    if not isinstance(sets, list) or len(sets) > MAX_MICRO_SETS:
        problems.append(f"{where}.sets: not a list of at most {MAX_MICRO_SETS}")
        return
    for index, found in enumerate(sets):
        _check_micro_set(found, f"{where}.sets[{index}]", problems)


def _check_head(answers: dict, problems: list[str]) -> None:
    """The first keys a main session and a micro-session share."""
    if answers.get("format") != FORMAT:
        problems.append(f"format: expected {FORMAT}")
    plan = answers.get("plan")
    if plan is not None and not (isinstance(plan, str) and 0 < len(plan) <= MAX_PLAN):
        problems.append(f"plan: not text of 1 to {MAX_PLAN} characters")


def _check_common(answers: dict, problems: list[str]) -> None:
    """The other keys a main session and a micro-session share."""
    if answers.get("mode") not in MODES:
        problems.append(f"mode: not one of {', '.join(MODES)}")
    if not _whole(answers.get("rung"), 0, 4):
        problems.append("rung: not an integer 0–4")
    parts = answers.get("parts", [])
    if (
        not isinstance(parts, list)
        or len(parts) > MAX_PARTS
        or not all(isinstance(p, str) and 0 < len(p) <= MAX_PART for p in parts)
    ):
        problems.append(f"parts: not a list of at most {MAX_PARTS} texts of 1 to {MAX_PART}")
    if "steps" in answers and not _whole(answers["steps"], 0, 50):
        problems.append("steps: not an integer 0–50")
    if "leg" in answers and answers["leg"] not in ("yes", "no"):
        problems.append("leg: not yes or no")
    started = answers.get("started_at")
    if started is not None and not (isinstance(started, str) and UTC.match(started)):
        problems.append("started_at: not an ISO 8601 UTC timestamp")


def validate_micro(answers: dict) -> list[str]:
    """A micro-session's answers (D109): the shared keys and its items."""
    problems: list[str] = []
    allowed = {"format", "type", "plan", "mode", "rung", "steps", "parts", "leg", "started_at"}
    _keys(answers, allowed | {"items"}, "answers", problems)
    _check_head(answers, problems)
    _check_common(answers, problems)
    items = answers.get("items")
    if not isinstance(items, list) or not 0 < len(items) <= MAX_MICRO_ITEMS:
        problems.append(f"items: not a list of 1 to {MAX_MICRO_ITEMS}")
        return problems
    for index, item in enumerate(items):
        _check_micro_item(item, f"items[{index}]", problems)
    return problems


def is_micro(answers) -> bool:
    return isinstance(answers, dict) and answers.get("type") == MICRO


def validate_answers(answers) -> list[str]:
    """Problems with a strength entry's answers; an empty list means valid. The Worker's
    journal_app/src/strength_entry.js applies the same rules."""
    if not isinstance(answers, dict):
        return ["answers is not an object"]
    if "type" in answers:
        if answers["type"] != MICRO:
            return [f"type: only {MICRO} is sent"]
        return validate_micro(answers)
    problems: list[str] = []
    allowed = {"format", "plan", "session", "mode", "rung", "steps", "parts", "leg"}
    allowed |= {"started_at", "lifts"}
    _keys(answers, allowed, "answers", problems)
    _check_head(answers, problems)
    session = answers.get("session")
    if not isinstance(session, str) or not 0 < len(session) <= 8:
        problems.append("session: not a session name of 1 to 8 characters")
    _check_common(answers, problems)
    lifts = answers.get("lifts")
    if not isinstance(lifts, list) or not 0 < len(lifts) <= MAX_LIFTS:
        problems.append(f"lifts: not a list of 1 to {MAX_LIFTS}")
        return problems
    for index, item in enumerate(lifts):
        _check_lift(item, f"lifts[{index}]", problems)
    return problems


# --- sessions as the planner reads them -------------------------------------------------------


@dataclass(frozen=True)
class SetDone:
    kind: str
    kg: float | None
    reps: int
    letter: str
    rest_s: int | None = None
    at: str | None = None
    form: bool = False
    left4: bool = False
    draining: bool = False
    slipping: bool = False
    too_hard: bool = False
    past: bool = False

    def as_dict(self) -> dict:
        out = {"kind": self.kind, "kg": self.kg, "reps": self.reps, "letter": self.letter}
        if self.rest_s is not None:
            out["rest_s"] = self.rest_s
        if self.at is not None:
            out["at"] = self.at
        for tap in TAPS:
            if getattr(self, tap):
                out[tap] = True
        return out

    @classmethod
    def from_dict(cls, values: dict) -> SetDone:
        return cls(
            kind=values["kind"],
            kg=None if values.get("kg") is None else float(values["kg"]),
            reps=int(values["reps"]),
            letter=values["letter"],
            rest_s=values.get("rest_s"),
            at=values.get("at"),
            **{tap: bool(values.get(tap)) for tap in TAPS},
        )


@dataclass(frozen=True)
class LiftDone:
    lift: str
    tier: int
    rung: int
    target: str | None
    kg: float | None
    reps: int | None
    range: tuple[int, int] | None
    goal: int | None
    cap: int | None
    warm_up: str
    ended: str
    sets: tuple[SetDone, ...]

    @property
    def rm(self) -> SetDone | None:
        return next((s for s in self.sets if s.kind == "rm"), None)

    @property
    def follow_ups(self) -> list[SetDone]:
        return [s for s in self.sets if s.kind == "follow"]

    @property
    def range_sets(self) -> list[SetDone]:
        return [s for s in self.sets if s.kind == "range"]

    @property
    def counted(self) -> int:
        """Follow-ups that count toward progress: within the cap, never extra sets (D101)."""
        done = len(self.follow_ups)
        return done if self.cap is None else min(done, self.cap)

    @property
    def held(self) -> bool:
        return self.rung >= 2

    @property
    def done(self) -> bool:
        return any(s.kind != "extra" for s in self.sets)

    def as_dict(self) -> dict:
        return {
            "lift": self.lift,
            "tier": self.tier,
            "rung": self.rung,
            "target": self.target,
            "kg": self.kg,
            "reps": self.reps,
            "range": list(self.range) if self.range else None,
            "goal": self.goal,
            "cap": self.cap,
            "warm_up": self.warm_up,
            "ended": self.ended,
            "sets": [s.as_dict() for s in self.sets],
        }

    @classmethod
    def from_dict(cls, values: dict) -> LiftDone:
        span = values.get("range")
        return cls(
            lift=values["lift"],
            tier=int(values["tier"]),
            rung=int(values["rung"]),
            target=values.get("target"),
            kg=None if values.get("kg") is None else float(values["kg"]),
            reps=values.get("reps"),
            range=(int(span[0]), int(span[1])) if span else None,
            goal=values.get("goal"),
            cap=values.get("cap"),
            warm_up=values.get("warm_up", "none"),
            ended=values.get("ended", "done"),
            sets=tuple(SetDone.from_dict(s) for s in values.get("sets") or ()),
        )


@dataclass(frozen=True)
class SessionDone:
    entry_id: str
    date: str  # the session's local date (the entry's date)
    submitted_at: str  # UTC, when the phone saved it
    session: str
    mode: str
    rung: int
    steps: int | None
    leg: str | None
    parts: tuple[str, ...]
    plan: str | None
    lifts: tuple[LiftDone, ...]
    # The session's first tap on the phone (UTC), for matching it to a watch activity by time
    # (D109). Not in as_dict: the planner reads no times.
    started_at: str | None = None

    def as_dict(self) -> dict:
        return {
            "entry_id": self.entry_id,
            "date": self.date,
            "submitted_at": self.submitted_at,
            "session": self.session,
            "mode": self.mode,
            "rung": self.rung,
            "steps": self.steps,
            "leg": self.leg,
            "parts": list(self.parts),
            "plan": self.plan,
            "lifts": [lift.as_dict() for lift in self.lifts],
        }

    @classmethod
    def from_dict(cls, values: dict) -> SessionDone:
        return cls(
            entry_id=values["entry_id"],
            date=values["date"],
            submitted_at=values["submitted_at"],
            session=values["session"],
            mode=values["mode"],
            rung=int(values["rung"]),
            steps=values.get("steps"),
            leg=values.get("leg"),
            parts=tuple(values.get("parts") or ()),
            plan=values.get("plan"),
            lifts=tuple(LiftDone.from_dict(lift) for lift in values["lifts"]),
            started_at=values.get("started_at"),
        )


def session_from_entry(entry) -> SessionDone:
    """A synced journal entry (journal.store.Entry) of kind `strength` as the planner reads it."""
    answers = entry.answers
    return SessionDone.from_dict(
        {
            "entry_id": entry.id,
            "date": entry.entry_date,
            "submitted_at": entry.submitted_at_utc,
            "session": answers["session"],
            "mode": answers["mode"],
            "rung": answers["rung"],
            "steps": answers.get("steps"),
            "leg": answers.get("leg"),
            "parts": answers.get("parts") or [],
            "plan": answers.get("plan"),
            "lifts": answers["lifts"],
            "started_at": answers.get("started_at"),
        }
    )


def sessions_from_entries(entries) -> tuple[list[SessionDone], list[str]]:
    """Valid, not deleted main strength sessions in session order, and the ids of invalid
    entries. Micro-sessions (D109) are left out: they never feed the main lifts."""
    found, invalid = [], []
    for entry in entries:
        if entry.kind != KIND or entry.deleted_at_utc is not None:
            continue
        if validate_answers(entry.answers):
            invalid.append(entry.id)
            continue
        if is_micro(entry.answers):
            continue
        found.append(session_from_entry(entry))
    found.sort(key=lambda s: (s.date, s.submitted_at, s.entry_id))
    return found, invalid


# --- micro-sessions (D109) --------------------------------------------------------------------


@dataclass(frozen=True)
class MicroSet:
    kg: float | None
    reps: int
    letter: str
    at: str | None = None

    def as_dict(self) -> dict:
        out = {"kg": self.kg, "reps": self.reps, "letter": self.letter}
        if self.at is not None:
            out["at"] = self.at
        return out

    @classmethod
    def from_dict(cls, values: dict) -> MicroSet:
        kg = values.get("kg")
        return cls(
            None if kg is None else float(kg),
            int(values["reps"]),
            values["letter"],
            values.get("at"),
        )


@dataclass(frozen=True)
class MicroItemDone:
    item: str
    kind: str
    lift: str | None
    region: str
    kg: float | None
    reps: int | None
    range: tuple[int, int] | None
    goal: int | None
    warm_ups: int | None
    minutes: int | None
    speed: str | None
    ended: str
    sets: tuple[MicroSet, ...]

    @property
    def harder(self) -> bool:
        """A set rated harder than easy: it ended the item (D109)."""
        return any(s.letter != "easy" for s in self.sets)

    def as_dict(self) -> dict:
        return {
            "item": self.item,
            "kind": self.kind,
            "lift": self.lift,
            "region": self.region,
            "kg": self.kg,
            "reps": self.reps,
            "range": list(self.range) if self.range else None,
            "goal": self.goal,
            "warm_ups": self.warm_ups,
            "minutes": self.minutes,
            "speed": self.speed,
            "ended": self.ended,
            "sets": [s.as_dict() for s in self.sets],
        }

    @classmethod
    def from_dict(cls, values: dict) -> MicroItemDone:
        span = values.get("range")
        kg = values.get("kg")
        return cls(
            item=values["item"],
            kind=values["kind"],
            lift=values.get("lift"),
            region=values["region"],
            kg=None if kg is None else float(kg),
            reps=values.get("reps"),
            range=(int(span[0]), int(span[1])) if span else None,
            goal=values.get("goal"),
            warm_ups=values.get("warm_ups"),
            minutes=values.get("minutes"),
            speed=values.get("speed"),
            ended=values.get("ended", "done"),
            sets=tuple(MicroSet.from_dict(x) for x in values.get("sets") or ()),
        )


@dataclass(frozen=True)
class MicroDone:
    """A micro-session as the planner and the record read it."""

    entry_id: str
    date: str
    submitted_at: str  # UTC: the save, its last tap
    mode: str
    rung: int
    steps: int | None
    leg: str | None
    parts: tuple[str, ...]
    plan: str | None
    started_at: str | None  # UTC: the countdown's start, if it was started
    items: tuple[MicroItemDone, ...]

    def as_dict(self) -> dict:
        return {
            "entry_id": self.entry_id,
            "date": self.date,
            "submitted_at": self.submitted_at,
            "mode": self.mode,
            "rung": self.rung,
            "steps": self.steps,
            "leg": self.leg,
            "parts": list(self.parts),
            "plan": self.plan,
            "started_at": self.started_at,
            "items": [item.as_dict() for item in self.items],
        }

    @classmethod
    def from_dict(cls, values: dict) -> MicroDone:
        return cls(
            entry_id=values["entry_id"],
            date=values["date"],
            submitted_at=values["submitted_at"],
            mode=values["mode"],
            rung=int(values["rung"]),
            steps=values.get("steps"),
            leg=values.get("leg"),
            parts=tuple(values.get("parts") or ()),
            plan=values.get("plan"),
            started_at=values.get("started_at"),
            items=tuple(MicroItemDone.from_dict(item) for item in values["items"]),
        )


def micro_from_entry(entry) -> MicroDone:
    answers = entry.answers
    return MicroDone.from_dict(
        {
            **{k: answers.get(k) for k in ("mode", "rung", "steps", "leg", "plan", "started_at")},
            "entry_id": entry.id,
            "date": entry.entry_date,
            "submitted_at": entry.submitted_at_utc,
            "parts": answers.get("parts") or [],
            "items": answers["items"],
        }
    )


def micro_from_entries(entries) -> list[MicroDone]:
    """Valid, not deleted micro-sessions in order (invalid ones are counted with the main
    sessions' by `sessions_from_entries`)."""
    found = [
        micro_from_entry(entry)
        for entry in entries
        if entry.kind == KIND
        and entry.deleted_at_utc is None
        and is_micro(entry.answers)
        and not validate_answers(entry.answers)
    ]
    found.sort(key=lambda m: (m.date, m.submitted_at, m.entry_id))
    return found


# --- strength_log.parquet ---------------------------------------------------------------------

LOG_COLUMNS = {
    "entry_id": "string",
    "date": "datetime64[us]",
    "submitted_at_utc": "datetime64[us, UTC]",
    "started_at_utc": "datetime64[us, UTC]",  # the session's first tap; null on a card
    "session": "string",
    "mode": "string",
    "plan": "string",
    "session_rung": "Int64",
    "leg": "string",
    "lift": "string",
    "tier": "Int64",
    "lift_rung": "Int64",
    "target": "string",
    "planned_kg": "float64",
    "planned_reps": "Int64",
    "goal": "Int64",
    "cap": "Int64",
    "warm_up": "string",
    "ended": "string",
    "set_index": "Int64",
    "kind": "string",
    "kg": "float64",
    "reps": "Int64",
    "letter": "string",
    "rest_s": "Int64",
    "at_utc": "datetime64[us, UTC]",
    "counted": "boolean",
    **{tap: "boolean" for tap in TAPS},
    # D109: main or micro; a micro set's item kind (practice sets are not working sets) and
    # the item's bar-speed tap.
    "entry_type": "string",
    "item_kind": "string",
    "speed": "string",
}


def _micro_rows(micro: list[MicroDone]) -> list[dict]:
    rows = []
    for done in micro:
        for item in done.items:
            for index, found in enumerate(item.sets, start=1):
                rows.append(
                    {
                        "entry_id": done.entry_id,
                        "date": pd.Timestamp(done.date),
                        "submitted_at_utc": pd.Timestamp(done.submitted_at),
                        "started_at_utc": (
                            pd.Timestamp(done.started_at) if done.started_at else pd.NaT
                        ),
                        "mode": done.mode,
                        "plan": done.plan,
                        "session_rung": done.rung,
                        "leg": done.leg,
                        "lift": item.item,
                        "lift_rung": done.rung,
                        "target": "easy",
                        "planned_kg": item.kg,
                        "planned_reps": item.reps,
                        "goal": item.goal,
                        "warm_up": "usual" if item.warm_ups else "none",
                        "ended": item.ended,
                        "set_index": index,
                        "kind": "practice" if item.kind == "practice" else "range",
                        "kg": found.kg,
                        "reps": found.reps,
                        "letter": found.letter,
                        "at_utc": pd.Timestamp(found.at) if found.at else pd.NaT,
                        **dict.fromkeys(TAPS, False),
                        "entry_type": MICRO,
                        "item_kind": item.kind,
                        "speed": item.speed,
                    }
                )
    return rows


def log_table(sessions: list[SessionDone], micro: list[MicroDone] = ()) -> pd.DataFrame:
    """One row per set (D103), in session order, then the micro-sessions' sets (D109).
    `counted`: a follow-up within the cap."""
    rows = []
    for session in sessions:
        for lift in session.lifts:
            follow = 0
            for index, done in enumerate(lift.sets, start=1):
                counted = None
                if done.kind == "follow":
                    follow += 1
                    counted = lift.cap is None or follow <= lift.cap
                elif done.kind == "extra":
                    counted = False
                rows.append(
                    {
                        "entry_id": session.entry_id,
                        "date": pd.Timestamp(session.date),
                        "submitted_at_utc": pd.Timestamp(session.submitted_at),
                        "started_at_utc": (
                            pd.Timestamp(session.started_at) if session.started_at else pd.NaT
                        ),
                        "session": session.session,
                        "mode": session.mode,
                        "plan": session.plan,
                        "session_rung": session.rung,
                        "leg": session.leg,
                        "lift": lift.lift,
                        "tier": lift.tier,
                        "lift_rung": lift.rung,
                        "target": lift.target,
                        "planned_kg": lift.kg,
                        "planned_reps": lift.reps,
                        "goal": lift.goal,
                        "cap": lift.cap,
                        "warm_up": lift.warm_up,
                        "ended": lift.ended,
                        "set_index": index,
                        "kind": done.kind,
                        "kg": done.kg,
                        "reps": done.reps,
                        "letter": done.letter,
                        "rest_s": done.rest_s,
                        "at_utc": pd.Timestamp(done.at) if done.at else pd.NaT,
                        "counted": counted,
                        **{tap: getattr(done, tap) for tap in TAPS},
                        "entry_type": "main",
                    }
                )
    rows += _micro_rows(list(micro))
    frame = pd.DataFrame(rows, columns=list(LOG_COLUMNS))
    if frame.empty:
        return frame.astype(LOG_COLUMNS)
    frame["submitted_at_utc"] = pd.to_datetime(frame["submitted_at_utc"], utc=True)
    frame["started_at_utc"] = pd.to_datetime(frame["started_at_utc"], utc=True)
    frame["at_utc"] = pd.to_datetime(frame["at_utc"], utc=True)
    return frame.astype(LOG_COLUMNS)
