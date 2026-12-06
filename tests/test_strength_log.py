"""M15 acceptance 9 (the PC's half) and 10: the `strength` entry's checks, its trip through
journal.sqlite, and `strength_log.parquet`, one row per set, reproduced byte for byte. The
Worker's checks (journal_app/src/strength_entry.js) are tested against the same payloads in
vitest. Made-up sessions only."""

from __future__ import annotations

import copy
import json

import pandas as pd
import pytest

from coach.config import REPO_ROOT
from coach.journal.questions import validate_answers as validate_any
from coach.journal.store import Entry, JournalStore
from coach.pipeline import STRENGTH_LOG_NAME, rebuild_journal
from coach.strength.log import (
    LOG_COLUMNS,
    SessionDone,
    log_table,
    sessions_from_entries,
    validate_answers,
)
from tests.micro_data import micro_entry, mobility, practice, ranged
from tests.strength_data import DAY, range_lift, rm_lift, session

PAYLOADS = REPO_ROOT / "journal_app" / "test" / "fixtures" / "strength_entries.json"


def answers_of(found: SessionDone) -> dict:
    out = found.as_dict()
    for key in ("entry_id", "date", "submitted_at"):
        out.pop(key)
    out["format"] = 1
    out["started_at"] = "2026-12-01T17:00:00Z"
    return out


def entry_of(found: SessionDone, seq: int = 1, deleted: str | None = None) -> Entry:
    return Entry(
        id=found.entry_id,
        source="app",
        kind="strength",
        entry_date=found.date,
        submitted_at_utc=found.submitted_at,
        utc_offset_min=60,
        questions_version=3,
        answers=answers_of(found),
        deleted_at_utc=deleted,
        seq=seq,
        raw_path=None,
    )


GOOD = answers_of(
    session(
        DAY,
        rm_lift(rm=(4, "middle"), follow=5, cap=4, extra=1, form=True),
        range_lift(reps=(13, 11)),
        rm_lift("Lift Two", tier=2, rung=4, rm=None, follow=1, ended="pain"),
    )
)


def broken(change) -> dict:
    found = copy.deepcopy(GOOD)
    change(found)
    return found


BAD = {
    "unknown field": lambda a: a.update(colour="red"),
    "format": lambda a: a.update(format=2),
    "mode": lambda a: a.update(mode="practice"),
    "rung": lambda a: a.update(rung=5),
    "leg": lambda a: a.update(leg="maybe"),
    "parts": lambda a: a.update(parts=["x" * 301]),
    "no lifts": lambda a: a.update(lifts=[]),
    "lift name": lambda a: a["lifts"][0].update(lift=""),
    "tier": lambda a: a["lifts"][0].update(tier=4),
    "ended": lambda a: a["lifts"][0].update(ended="tired"),
    "warm-up": lambda a: a["lifts"][0].update(warm_up="cold"),
    "range": lambda a: a["lifts"][1].update(range=[12, 9]),
    "set kind": lambda a: a["lifts"][0]["sets"][0].update(kind="warm"),
    "letter": lambda a: a["lifts"][0]["sets"][0].update(letter="E"),
    "reps": lambda a: a["lifts"][0]["sets"][0].update(reps=101),
    "kg": lambda a: a["lifts"][0]["sets"][0].update(kg=-1),
    "tap sent as false": lambda a: a["lifts"][0]["sets"][0].update(left4=False),
    "rest": lambda a: a["lifts"][0]["sets"][0].update(rest_s=99999),
    "set field": lambda a: a["lifts"][0]["sets"][0].update(note="x"),
    "too many sets": lambda a: a["lifts"][0].update(sets=a["lifts"][0]["sets"] * 10),
    "at": lambda a: a["lifts"][0]["sets"][0].update(at="yesterday"),
}


# D109: a micro-session's entry, `strength` of type `micro` (no migration). Made up.
MICRO_GOOD = micro_entry(
    DAY,
    ranged("Item Up", 6.0, 12, 11),
    practice("Practice One", "Lift One", 55.0, speed="fast"),
    mobility(),
    started="11:40:00",
    saved="11:48:30",
    leg="no",
    number=1,
).answers


def micro_broken(change) -> dict:
    found = copy.deepcopy(MICRO_GOOD)
    change(found)
    return found


MICRO_BAD = {
    "micro: another type": lambda a: a.update(type="mini"),
    "micro: unknown field": lambda a: a.update(colour="red"),
    "micro: a main session's key": lambda a: a.update(session="X"),
    "micro: lifts instead of items": lambda a: a.update(lifts=a.pop("items")),
    "micro: no items": lambda a: a.update(items=[]),
    "micro: too many items": lambda a: a.update(items=a["items"] * 2),
    "micro: format": lambda a: a.update(format=2),
    "micro: rung": lambda a: a.update(rung=5),
    "micro: started_at": lambda a: a.update(started_at="yesterday"),
    "micro: item kind": lambda a: a["items"][0].update(kind="cardio"),
    "micro: region": lambda a: a["items"][0].update(region="core"),
    "micro: ended": lambda a: a["items"][0].update(ended="tired"),
    "micro: range": lambda a: a["items"][0].update(range=[20, 12]),
    "micro: speed": lambda a: a["items"][1].update(speed="quick"),
    "micro: minutes": lambda a: a["items"][2].update(minutes=11),
    "micro: an RM": lambda a: a["items"][0]["sets"][0].update(kind="rm"),
    "micro: letter": lambda a: a["items"][0]["sets"][0].update(letter="E"),
    "micro: reps": lambda a: a["items"][0]["sets"][0].update(reps=101),
    "micro: kg": lambda a: a["items"][0]["sets"][0].update(kg=-1),
    "micro: too many sets": lambda a: a["items"][0].update(sets=a["items"][0]["sets"] * 6),
    "micro: item name": lambda a: a["items"][0].update(item=""),
}


def test_a_good_entry_passes_both_checks():
    assert validate_answers(GOOD) == []
    assert validate_any("strength", GOOD) == []


@pytest.mark.parametrize("name", list(BAD))
def test_each_fault_is_refused(name):
    assert validate_answers(broken(BAD[name]))


def test_a_good_micro_session_passes_both_checks():
    assert validate_answers(MICRO_GOOD) == []
    assert validate_any("strength", MICRO_GOOD) == []


@pytest.mark.parametrize("name", list(MICRO_BAD))
def test_each_micro_fault_is_refused(name):
    assert validate_answers(micro_broken(MICRO_BAD[name]))


def test_the_shared_payloads_are_current():
    """The Worker's vitest checks the same good and bad payloads. Rewrite with
    COACH_WRITE_FIXTURES=1."""
    import os

    payloads = {
        "good": GOOD,
        "bad": {name: broken(change) for name, change in BAD.items()},
        "micro_good": MICRO_GOOD,
        "micro_bad": {name: micro_broken(change) for name, change in MICRO_BAD.items()},
    }
    text = json.dumps(payloads, ensure_ascii=False, indent=1) + "\n"
    if os.environ.get("COACH_WRITE_FIXTURES") == "1":
        PAYLOADS.write_text(text, encoding="utf-8")
    assert json.loads(PAYLOADS.read_text(encoding="utf-8")) == payloads


def test_the_entry_round_trips_through_the_journal(tmp_path):
    made = [session(DAY, rm_lift(rm=(4, "easy"), follow=3)), session(DAY, range_lift())]
    with JournalStore(tmp_path / "journal.sqlite") as journal:
        journal.apply([entry_of(s, i + 1) for i, s in enumerate(made)], "app", 2)
        found, invalid = sessions_from_entries(journal.entries())
    assert invalid == []
    for original, back in zip(made, found, strict=True):
        assert back.as_dict() == original.as_dict()


def test_deleted_and_invalid_entries_are_left_out():
    good = session(DAY, rm_lift())
    bad = entry_of(session(DAY, rm_lift()))
    bad.answers["rung"] = 9
    gone = entry_of(session(DAY, rm_lift()), deleted="2026-12-02T08:00:00Z")
    found, invalid = sessions_from_entries([entry_of(good), bad, gone])
    assert [s.entry_id for s in found] == [good.entry_id] and invalid == [bad.id]


def test_the_log_has_one_row_per_set():
    found = session(DAY, rm_lift(rm=(4, "middle"), follow=5, cap=4, extra=1))
    table = log_table([found])
    assert list(table.columns) == list(LOG_COLUMNS)
    assert len(table) == 1 + 5 + 1
    assert table["kind"].tolist() == ["rm"] + ["follow"] * 5 + ["extra"]
    # A follow-up counts within the cap; an extra set never does; an RM is not a follow-up.
    assert table["counted"].tolist()[1:] == [True, True, True, True, False, False]
    assert pd.isna(table["counted"].iloc[0])
    assert log_table([]).empty and list(log_table([]).columns) == list(LOG_COLUMNS)


def test_rebuild_writes_the_log_and_reproduces_it(settings):
    made = [session(DAY, rm_lift(rm=(4, "easy"), follow=3)), session(DAY, range_lift())]
    with JournalStore(settings.journal_db_path) as journal:
        journal.apply([entry_of(s, i + 1) for i, s in enumerate(made)], "app", 2)
    rebuild_journal(settings)
    path = settings.processed_dir / STRENGTH_LOG_NAME
    first = path.read_bytes()
    rebuild_journal(settings)
    assert path.read_bytes() == first
    table = pd.read_parquet(path)
    assert len(table) == 4 + 3 and set(table["entry_id"]) == {s.entry_id for s in made}
