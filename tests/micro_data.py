"""Made-up office micro-session data for the tests (D109), on the made-up strength folder
(tests/fixtures/strength): a micro list, two tier-3 lifts marked `move`, and builders for
logged micro-sessions, as journal entries and as the phone holds them. Nothing here is real,
and nothing here is anyone's program (D98)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

from coach.journal.store import Entry
from coach.strength.log import MicroDone, SessionDone, micro_from_entry
from coach.strength.rules_file import Lift, MicroItem, parse_micro

MICRO_CSV = (
    "item,kind,lift,region,range_from,range_to,increment_kg,start_kg,sets,minutes\n"
    "Item Up,add,,upper,12,20,1,6,2,\n"
    "Item Low,add,,lower,10,15,2,10,2,\n"
    "Practice One,practice,Lift One,,,,,,,\n"
    "Practice Four,practice,Lift Four,,,,,,,\n"
    "Mobility Up,mobility,,upper,,,,,,4\n"
    "Mobility Hips,mobility,,other,,,,,,5\n"
)
MOVED = ("Lift Three", "Lift Six")  # tier 3: session X (upper) and session Y (lower)


def moved(lifts: list[Lift], names: tuple[str, ...] = MOVED) -> list[Lift]:
    """The lifts with `names` marked `move` (lifts.csv's `micro` column)."""
    return [replace(x, micro="move") if x.lift in names else x for x in lifts]


def micro_items(lifts: list[Lift], text: str = MICRO_CSV) -> list[MicroItem]:
    check = parse_micro(text, lifts)
    assert not check.problems, check.problems
    return check.items


# --- logged micro-sessions --------------------------------------------------------------------


def sets(kg: float | None, *reps: int, letters: tuple[str, ...] | None = None) -> list[dict]:
    letters = letters or tuple("easy" for _ in reps)
    return [{"kg": kg, "reps": r, "letter": x} for r, x in zip(reps, letters, strict=True)]


def ranged(
    name: str,
    kg: float,
    *reps: int,
    kind: str = "add",
    region: str = "upper",
    span: tuple[int, int] = (12, 20),
    goal: int = 2,
    letters: tuple[str, ...] | None = None,
    target: int | None = None,
) -> dict:
    """An add item or a moved lift as logged."""
    done = sets(kg, *reps, letters=letters)
    harder = any(x["letter"] != "easy" for x in done)
    out = {"item": name, "kind": kind, "region": region}
    if kind == "move":
        out["lift"] = name
    out.update(kg=kg, reps=target or span[0], goal=goal, range=list(span))
    out.update(ended="harder" if harder else "done", sets=done)
    return out


def practice(
    name: str, lift: str, kg: float, count: int = 3, speed: str | None = None, region="lower"
) -> dict:
    out = {"item": name, "kind": "practice", "region": region, "lift": lift, "kg": kg}
    out.update(reps=2, goal=count, warm_ups=1)
    if speed:
        out["speed"] = speed
    out.update(ended="done", sets=sets(kg, *([2] * count)))
    return out


def mobility(name: str = "Mobility Up", minutes: int = 4, region: str = "upper") -> dict:
    return {
        "item": name,
        "kind": "mobility",
        "region": region,
        "minutes": minutes,
        "ended": "done",
        "sets": [],
    }


_COUNTER = [0]


def micro_entry(
    day: date,
    *items: dict,
    saved: str = "11:50:00",
    started: str | None = None,
    rung: int = 0,
    leg: str | None = None,
    number: int | None = None,
) -> Entry:
    """A micro-session's journal entry: saved at `saved` (UTC), its countdown started at
    `started` (UTC) when given."""
    if number is None:
        _COUNTER[0] += 1
        number = _COUNTER[0]
    answers = {
        "format": 1,
        "type": "micro",
        "plan": "made-up",
        "mode": "live" if started else "card",
        "rung": rung,
        "steps": rung,
        "parts": [],
    }
    if leg:
        answers["leg"] = leg
    if started:
        answers["started_at"] = f"{day.isoformat()}T{started}Z"
    answers["items"] = list(items)
    return Entry(
        id=f"00000000-0000-4000-9000-{number:012d}",
        source="app",
        kind="strength",
        entry_date=day.isoformat(),
        submitted_at_utc=f"{day.isoformat()}T{saved}Z",
        utc_offset_min=60,
        questions_version=3,
        answers=answers,
        deleted_at_utc=None,
        seq=number,
        raw_path=None,
    )


def done(entry: Entry) -> MicroDone:
    return micro_from_entry(entry)


def phone_entry(entry: Entry) -> dict:
    """An entry as the phone holds it (sent or queued)."""
    return {
        "id": entry.id,
        "kind": entry.kind,
        "entry_date": entry.entry_date,
        "submitted_at_utc": entry.submitted_at_utc,
        "deleted_at_utc": entry.deleted_at_utc,
        "answers": entry.answers,
    }


def main_phone_entry(found: SessionDone) -> dict:
    """A main session as the phone holds it."""
    answers = found.as_dict()
    for key in ("entry_id", "date", "submitted_at"):
        answers.pop(key)
    answers["format"] = 1
    return {
        "id": found.entry_id,
        "kind": "strength",
        "entry_date": found.date,
        "submitted_at_utc": found.submitted_at,
        "deleted_at_utc": None,
        "answers": answers,
    }
