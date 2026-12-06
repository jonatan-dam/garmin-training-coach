"""M15 acceptance 7 and 11: no look-ahead, and the record and tuning. The record is append-only;
replay with unchanged settings reproduces every stored plan; one changed setting changes only
the plans it affects; a change without a note stops new plans; the review's counts equal the
record's; practice stores nothing. Made-up data only."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from coach.analysis import views
from coach.journal.store import JournalStore
from coach.strength.reports import replay_text, review_text
from coach.strength.service import history, make
from coach.strength.settings import StrengthConfig, StrengthSettings
from coach.strength.store import StrengthStore
from tests.strength_data import DAY, copy_folder, range_lift, rm_lift, session
from tests.test_strength_log import entry_of

CET = timezone(timedelta(hours=1))


def at(days: int, hour: int = 7) -> datetime:
    return datetime(DAY.year, DAY.month, DAY.day, hour, tzinfo=CET) + timedelta(days=days)


@pytest.fixture
def setup(settings, tmp_path):
    folder = copy_folder(tmp_path / "strength")
    return replace(settings, strength=StrengthConfig(mode="live", folder=str(folder)))


def log(settings, *sessions) -> None:
    with JournalStore(settings.journal_db_path) as journal:
        start = journal.cursor("app")
        entries = [entry_of(s, start + i + 1) for i, s in enumerate(sessions)]
        journal.apply(entries, "app", start + len(sessions))


def tables(settings):
    return views.load_tables(settings.processed_dir)


def make_live(settings, when: datetime):
    with StrengthStore(settings.strength_db_path) as store:
        return make(settings, tables(settings), when, store=store)


def test_the_record_is_append_only(setup):
    made = make_live(setup, at(0))
    assert made.stored and made.plan_id == 1
    with StrengthStore(setup.strength_db_path) as store:
        store.add_note(at(0, 9).isoformat(), "a made-up note", {}, None)
        store.add_published(1, at(0, 10).isoformat())
        store.add_review(at(0, 11).isoformat(), DAY, DAY)
        store.add_switch(at(0, 12).isoformat(), "live", DAY.isoformat())
    with sqlite3.connect(setup.strength_db_path) as conn:
        for table in ("plans", "rules_versions", "notes", "published", "reviews", "switches"):
            with pytest.raises(sqlite3.DatabaseError, match="append-only"):
                conn.execute(f"DELETE FROM {table}")
        for sql in (
            "UPDATE plans SET made_at = 'x'",
            "DELETE FROM plans",
            "UPDATE rules_versions SET version = 0",
            "DELETE FROM notes",
        ):
            with pytest.raises(sqlite3.DatabaseError, match="append-only"):
                conn.execute(sql)


def test_live_stores_once_and_keeps_a_copy_of_the_rules(setup):
    first = make_live(setup, at(0))
    again = make_live(setup, at(0, 8))  # the same inputs an hour later: not stored again
    assert first.stored and not again.stored and again.plan_id == first.plan_id
    with StrengthStore(setup.strength_db_path) as store:
        assert len(store.plans()) == 1
        versions = store.rules_versions()
        assert len(versions) == 1 and versions[0]["version"] == 7
        files = store.rules_files(versions[0]["sha256"])
        assert set(files) >= {"rules.toml", "tables/grades.csv"}
    assert first.block["plan"] == again.block["plan"]


def test_practice_and_dry_runs_store_nothing(setup):
    practice = replace(setup, strength=replace(setup.strength, mode="practice"))
    with StrengthStore(practice.strength_db_path) as store:
        made = make(practice, tables(practice), at(0), store=store)
        dry = make(setup, tables(setup), at(0), store=store, dry_run=True)
        assert store.plans() == []
    assert made.block is not None and made.block["mode"] == "practice" and not made.stored
    assert dry.block is not None and not dry.stored


def test_a_change_without_a_note_stops_new_plans(setup):
    make_live(setup, at(0))
    changed = replace(
        setup,
        strength=replace(setup.strength, settings=StrengthSettings(cap_beyond_goal=0)),
    )
    blocked = make_live(changed, at(1))
    assert not blocked.stored and blocked.plan_id == 1
    assert any("no new plan until" in p for p in blocked.problems)
    assert blocked.block["problems"] == blocked.problems  # the phone sees it too
    with StrengthStore(setup.strength_db_path) as store:
        store.add_note(at(1, 9).isoformat(), "cap_beyond_goal 1 to 0", {}, None)
    noted = make_live(changed, at(1, 10))
    assert noted.stored and noted.plan_id == 2
    # Editing a table counts as a change too.
    grades = setup.strength_dir / "tables" / "grades.csv"
    grades.write_text(grades.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert not make_live(changed, at(2)).stored


def test_no_look_ahead(setup):
    log(setup, session(DAY, rm_lift(rm=(4, "easy"), target="easy", follow=3)))
    later = session(
        DAY + timedelta(days=2), rm_lift(rm=(5, "easy"), reps=5, target="easy", follow=4)
    )
    later = replace(later, submitted_at=f"{(DAY + timedelta(days=2)).isoformat()}T18:00:00Z")
    log(setup, later)
    # Made on day 1: the session submitted on day 2 is not seen.
    sessions, _ = history(setup.journal_db_path, at(1))
    assert len(sessions) == 1
    made = make_live(setup, at(1))
    with StrengthStore(setup.strength_db_path) as store:
        stored = store.plans()[0]
        assert len(stored.inputs["history"]) == 1
        before = (stored.plan, stored.inputs)
    make_live(setup, at(3))  # later data: a new plan, the stored one unchanged
    with StrengthStore(setup.strength_db_path) as store:
        plans = store.plans()
        assert (plans[0].plan, plans[0].inputs) == before and len(plans) == 2
    assert made.plans.sessions[0]["session"] == "Y"


def test_replay_reproduces_and_one_setting_changes_only_its_plans(setup):
    # Two far-easier sessions 3 days apart: the second load increase is held back by the pace.
    jump = rm_lift(rm=(4, "easy"), target="easy", left4=True, follow=3)
    log(setup, session(DAY, jump))
    make_live(setup, at(1))
    again = rm_lift(kg=87.5, rm=(4, "easy"), target="easy", left4=True, follow=3)
    log(setup, session(DAY + timedelta(days=3), again))
    make_live(setup, at(4))
    with StrengthStore(setup.strength_db_path) as store:
        assert len(store.plans()) == 2
        same = replay_text(store, {}, 12)
        assert same.startswith("Replay of 2 stored plans with their own settings: all reproduced.")
        # With a load increase allowed every day, only the second plan's Lift One differs: heavier.
        text = replay_text(store, {"load_every_days": 1}, 12)
    assert "1 prescription would differ (lighter 0, heavier 1, mixed 0)" in text
    lines = [line for line in text.splitlines() if line.startswith("Plan ")]
    assert len(lines) == 1 and "Plan 2" in lines[0] and "Lift One: kg 87.5 → 95.0" in lines[0]


def test_the_reviews_counts_equal_the_record(setup):
    made = [
        session(DAY, rm_lift(rm=(4, "middle"), follow=5, cap=4, extra=2), range_lift(reps=(13, 9))),
        session(
            DAY + timedelta(days=2),
            rm_lift("Lift Four", rm=(4, "hard")),
            rm_lift("Lift Five", tier=2, reps=8, rm=(6, "middle")),
            key="Y",
        ),
        session(DAY + timedelta(days=4), rm_lift("Lift Seven", ended="pain"), key="Z", rung=2),
    ]
    made[1] = replace(made[1], mode="card", parts=("Garmin's phase: build, recorded 6 Nov: 1",))
    log(setup, *made)
    sessions, _ = history(setup.journal_db_path, at(10))
    text = review_text(sessions, None, DAY, DAY + timedelta(days=6), "middle", 2)
    assert "Sessions: 3 (card 1, live 2)." in text
    assert "Rungs: rung 0 2, rung 2 1." in text
    assert "What added steps (sessions): Garmin's phase 1." in text
    assert "Sets past a cap (logged as extra): 2." in text
    assert "Lifts harder than planned: 2" in text  # Lift Four's hard RM, Lift Five's missed one
    assert "Poor sessions (2 or more lifts harder than planned): 1." in text
    assert "Lifts ended by pain: 1." in text
    assert "Lift One: 1 Dec" in text or "Lift One: Tue 1 Dec" in text
    assert review_text(
        sessions, None, DAY + timedelta(days=30), DAY + timedelta(days=31), "middle", 2
    ).endswith("No strength sessions logged in this period.")
