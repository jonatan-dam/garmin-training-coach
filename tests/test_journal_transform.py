"""journal.sqlite entries → journal_morning / journal_sessions tables."""

import pandas as pd

from coach.journal.store import Entry
from coach.journal.transform import build_morning, build_sessions

MORNING = {
    "recovery": 6,
    "sleep_quality": 3,
    "fatigue": 2,
    "soreness": 1,
    "stress": 3,
    "illness": "none",
    "injury_running": "none",
    "injury_strength": "none",
    "saw_garmin_first": "no",
}


def entry(entry_id, kind="morning", date="2026-10-27", at="2026-10-27T05:30:00.000Z", **kw):
    answers = kw.pop(
        "answers",
        MORNING if kind == "morning" else {"sport": "run", "session_rpe": 3, "performance": 3},
    )
    defaults = dict(
        source="app",
        utc_offset_min=60,
        questions_version=1,
        deleted_at_utc=None,
        seq=1,
        raw_path=None,
    )
    defaults.update(kw)
    return Entry(
        entry_id, kind=kind, entry_date=date, submitted_at_utc=at, answers=answers, **defaults
    )


def test_latest_morning_entry_for_a_date_wins():
    entries = [
        entry("late", at="2026-10-27T07:00:00.000Z", answers={**MORNING, "recovery": 8}),
        entry("early", at="2026-10-27T05:00:00.000Z"),
        entry("other-day", date="2026-10-26", at="2026-10-26T05:00:00.000Z"),
    ]
    df = build_morning(entries)
    assert list(df["entry_id"]) == ["other-day", "late"]
    assert list(df["recovery"]) == [6, 8]
    assert list(df["entries_for_date"]) == [1, 2]


def test_deleted_entries_are_dropped():
    df = build_morning([entry("gone", deleted_at_utc="2026-10-27T06:00:00Z"), entry("kept")])
    assert list(df["entry_id"]) == ["kept"]


def test_missing_optional_fields_are_null_not_empty_or_zero():
    df = build_morning([entry("a", answers={**MORNING, "notes": ""})])
    assert df["notes"].isna().all() and df["pain_location"].isna().all()
    assert str(df["recovery"].dtype) == "Int64"


def test_local_time_uses_stored_offset_across_dst():
    # Europe/Oslo: summer time +120 until 2026-10-25 01:00 UTC, then +60.
    df = build_sessions(
        [
            entry(
                "summer",
                kind="session",
                date="2026-10-24",
                at="2026-10-24T21:30:00Z",
                utc_offset_min=120,
            ),
            entry(
                "winter",
                kind="session",
                date="2026-10-25",
                at="2026-10-25T21:30:00Z",
                utc_offset_min=60,
            ),
        ]
    )
    assert list(df["submitted_local"]) == [
        pd.Timestamp("2026-10-24 23:30"),
        pd.Timestamp("2026-10-25 22:30"),
    ]
    assert str(df["submitted_at_utc"].dt.tz) == "UTC"


def test_backdated_entry_keeps_chosen_date():
    df = build_sessions([entry("s", kind="session", date="2026-10-20")])
    assert df["entry_date"].iloc[0] == pd.Timestamp("2026-10-20")
    assert df["submitted_local"].iloc[0] == pd.Timestamp("2026-10-27 06:30")


def test_sessions_keep_every_entry_and_empty_input_works():
    assert len(build_sessions([entry("a", kind="session"), entry("b", kind="session")])) == 2
    assert build_morning([]).empty and build_sessions([]).empty
