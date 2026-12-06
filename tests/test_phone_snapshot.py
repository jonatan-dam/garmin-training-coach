"""M8b: the phone snapshot, built from the made-up athlete (tests/dashboard_data.py). Nothing here
is real. The snapshot written by `test_shared_fixture_is_current` is the one the Worker's tests
use (journal_app/test/fixtures/snapshot.json), so both sides test the same data."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

from coach.analysis import views
from coach.analysis.deviations import FOOTER, _value
from coach.config import REPO_ROOT, Settings
from coach.features.config import RecoveryConfig
from coach.phone import snapshot as snap
from coach.phone.snapshot import SnapshotError, build_snapshot, encode, key_paths
from coach.recommend.card import make_plan
from coach.recommend.facts import gather_facts
from coach.recommend.settings import RefereeSettings
from coach.strength.rules_file import read_lifts
from tests.dashboard_data import write_processed

FIXTURE = REPO_ROOT / "journal_app" / "test" / "fixtures" / "snapshot.json"
WORKER_LIMITS = REPO_ROOT / "journal_app" / "src" / "snapshot.js"
TODAY = pd.Timestamp("2026-11-04")  # a Wednesday
PUBLISHED = datetime(2026, 11, 4, 7, 12, tzinfo=timezone(timedelta(hours=1)))
FETCHED = datetime(2026, 11, 4, 7, 10, tzinfo=timezone(timedelta(hours=1)))
SEED = 24  # this made-up history has short sleep flagged last night, with rates beside it
CONFIG = RecoveryConfig()

# Every key the phone may receive, written out here on purpose: adding a field to the snapshot
# means adding it here too, so nothing new leaves the PC unnoticed (acceptance 1).
METRIC = ["metric", "label", "value", "text", "usual", "usual_text", "score", "level", "partial"]
METRIC += ["wording"]
EXPECTED_PATHS = {
    "schema", "today", "published_at", "garmin_fetched_at", "problems", "sources", "night",
    "whole_day", "unfinished", "context", "window", "sessions", "days", "footer",
    "sources[].source", "sources[].last_date", "sources[].command",
    "night.date", "night.metrics", "night.garmin_hrv_status",
    *(f"night.metrics[].{k}" for k in METRIC),
    "whole_day.date", "whole_day.metrics",
    *(f"whole_day.metrics[].{k}" for k in METRIC),
    "unfinished.date", "unfinished.metrics",
    *(f"unfinished.metrics[].{k}" for k in METRIC),
    "context[].date", "context[].metric", "context[].label", "context[].word",
    "context[].flagged_days", "context[].too_few_days", "context[].rates", "context[].logged",
    "context[].rates[].label", "context[].rates[].on_flagged", "context[].rates[].on_other",
    "window.end", "window.items",
    *(f"window.items[].{k}" for k in ("key", "label", "value", "text", "average", "compare")),
    "window.items[].note",
    "sessions[].date", "sessions[].sessions", "sessions[].load", "sessions[].load_text",
    "sessions[].without_trimp", "sessions[].time_on_feet_text", "sessions[].note",
    *(
        f"sessions[].sessions[].{k}"
        for k in ("sport", "duration_text", "distance_text", "climb_text", "trimp_text")
    ),
    "sessions[].sessions[].session_rpe",  # added by the user, 2026-11-06 (P2)
    "days[].date", "days[].metrics", "days[].families",
    *(f"days[].metrics[].{k}" for k in METRIC),
    "days[].metrics[].trend_text", "days[].metrics[].trend_score", "days[].metrics[].sustained",
    "days[].families[].label", "days[].families[].level",
    # The referee's cards for today and tomorrow (M9, D63): fixed texts and the numbers the phone
    # needs to resolve them with its own check-in. No answer, note or health value.
    "cards",
    *(f"cards[].{k}" for k in ("date", "made_at", "rules_version", "cutoffs", "running")),
    *(f"cards[].{k}" for k in ("climbing", "strength", "info", "footer")),
    *(f"cards[].cutoffs[].{k}" for k in ("answer", "label", "low", "high")),
    *(f"cards[].running.{k}" for k in ("heads_up", "week_easy", "easy_answers", "lines")),
    "cards[].running.lines[].outcome", "cards[].running.lines[].text",
    "cards[].climbing.text", "cards[].climbing.quiet",
    *(f"cards[].strength.{k}" for k in ("none", "base", "parts", "answer", "illness")),
    *(f"cards[].strength.{k}" for k in ("illness_label", "injury", "injury_part")),
    *(f"cards[].strength.{k}" for k in ("check_in_part", "levels", "none_lines", "leg_rule")),
    "cards[].strength.none_lines[].outcome", "cards[].strength.none_lines[].text",
    # From rules version 3 (M15, D106): the planner's session and what turns the steps into its
    # rung on the phone.
    "cards[].strength.planner",
    *(f"cards[].strength.planner.{k}" for k in ("session", "poor_steps", "poor_part")),
    *(f"cards[].strength.planner.{k}" for k in ("rung_starts", "floor_part", "lines")),
    # The strength planner (M15, D102): every number the phone's session engine can show, the
    # dose and the texts. No body weight (added load only), no answer, note or health value.
    "strength",
    *(f"strength.{k}" for k in ("schema", "mode", "made_at", "plan", "session_mode")),
    *(f"strength.{k}" for k in ("rules_version", "rules_date", "letters", "next", "sessions")),
    *(f"strength.{k}" for k in ("lifts", "poor_steps", "poor_part", "recent", "seen")),
    *(f"strength.{k}" for k in ("log_until", "dose", "days", "cutoffs", "context", "problems")),
    "strength.texts",
    *(f"strength.letters[].{k}" for k in ("letter", "label", "text")),
    *(f"strength.sessions[].{k}" for k in ("session", "due", "lifts")),
    *(f"strength.lifts[].{k}" for k in ("lift", "tier", "region", "lower", "added_load")),
    *(f"strength.lifts[].{k}" for k in ("increment", "kg", "phase", "estimate", "reentry")),
    *(f"strength.lifts[].{k}" for k in ("rest", "letter", "reps", "rm_rest", "branches")),
    *(f"strength.lifts[].{k}" for k in ("warmup", "range", "sets", "gap_easy_from")),
    *(f"strength.lifts[].{k}" for k in ("gap_lighter_from", "lighter_kg", "lighter_warmup")),
    *(f"strength.lifts[].{k}" for k in ("phase_text", "reasons", "session")),
    *(f"strength.lifts[].branches[].{k}" for k in ("letter", "kind", "reps", "goal", "cap")),
    *(f"strength.dose.{k}" for k in ("answer", "illness", "illness_label", "injury")),
    *(f"strength.dose.{k}" for k in ("injury_part", "check_in_part", "levels", "none_lines")),
    "strength.dose.leg_rule",
    "strength.dose.none_lines[].outcome", "strength.dose.none_lines[].text",
    *(f"strength.days[].{k}" for k in ("date", "card", "none", "base", "parts")),
    *(f"strength.cutoffs[].{k}" for k in ("answer", "label", "low", "high")),
    *(f"strength.context.{k}" for k in ("stops_lowest", "rest_bounds_extra", "adjust_order")),
    *(f"strength.context.{k}" for k in ("extra_rest_s", "harder_rest_top", "harder_shift_letter")),
    *(f"strength.context.{k}" for k in ("harder_cap_at_goal", "rung_starts", "heavy_warm_up")),
    *(f"strength.context.{k}" for k in ("heavy_warm_up_steps", "max_sessions_7d")),
    *(f"strength.context.{k}" for k in ("min_rest_days", "kinds", "missed")),
    *(f"strength.context.kinds[].{k}" for k in ("kind", "label", "stop_from")),
    *(f"strength.context.missed[].{k}" for k in ("tier", "rm", "letter", "kind", "reps", "goal")),
    *(f"strength.texts.{k}" for k in ("card_title", "card_rules", "rungs", "leg_question")),
    *(f"strength.texts.{k}" for k in ("leg_yes", "heavy", "warm_up_question", "not_seen")),
    *(f"strength.texts.{k}" for k in ("no_day_dose", "no_phase_day", "no_check_in")),
    *(f"strength.texts.{k}" for k in ("no_plan_day", "floor_sessions", "floor_rest_one")),
    *(f"strength.texts.{k}" for k in ("floor_rest", "judgement", "footer")),
    # Office micro-sessions (D109): the candidates the phone picks from, with their timing and
    # texts; the referee's card names the micro-session from rules version 4.
    "cards[].strength.planner.micro",
    "strength.micro", "strength.micro_items",
    *(f"strength.micro.{k}" for k in ("schema", "days", "start", "start_weeks", "items_max")),
    *(f"strength.micro.{k}" for k in ("share", "practice_sets", "practice_reps", "moved_sets")),
    *(f"strength.micro.{k}" for k in ("timing", "week", "seen", "log_until", "texts")),
    *(f"strength.micro.timing.{k}" for k in ("budget_s", "rep_s", "setup_s", "rest_s")),
    *(f"strength.micro.timing.{k}" for k in ("warm_up_s", "change_s", "between_s")),
    *(f"strength.micro.texts.{k}" for k in ("title", "easy", "not_today", "no_items", "mobility")),
    *(f"strength.micro.texts.{k}" for k in ("why_rung", "why_illness", "why_injury", "leg_yes")),
    *(f"strength.micro.texts.{k}" for k in ("start_small", "practice_easy", "practice_plan")),
    *(f"strength.micro.texts.{k}" for k in ("lighter", "moved", "speed", "speeds", "done")),
    *(f"strength.micro.texts.{k}" for k in ("edit", "time_up", "judgement", "no_kg")),
    "strength.micro.texts.speeds[].speed", "strength.micro.texts.speeds[].label",
    *(f"strength.micro_items[].{k}" for k in ("item", "kind", "lift", "session", "region")),
    *(f"strength.micro_items[].{k}" for k in ("last", "kg", "reps", "range", "weekly", "owed")),
    *(f"strength.micro_items[].{k}" for k in ("count", "minutes", "from_kg", "from", "variant")),
    "strength.micro_items[].warmup",
}  # fmt: skip
FORBIDDEN_KEY = re.compile(
    r"weight|kcal|calor|protein|carb|fat_|note|notes|pain|lat|long|gps|position|key|token|secret",
    re.IGNORECASE,
)


def athlete(tmp_path: Path, **options) -> views.Tables:
    settings = Settings(data_dir=tmp_path / "TrainingData", db_dir=tmp_path / "local")
    write_processed(settings, TODAY, seed=options.pop("seed", SEED), **options)
    return views.load_tables(settings.processed_dir)


def make(tables: views.Tables, today=TODAY, **kwargs) -> dict:
    kwargs.setdefault("published_at", PUBLISHED)
    kwargs.setdefault("garmin_fetched_at", FETCHED)
    return build_snapshot(tables, today, CONFIG, **kwargs)


# Made-up facts of the strength planner, switched on tomorrow (rules version 3, D106), with
# micro-sessions from the same day (rules version 4, D109).
PLANNER = {
    "switch_date": (TODAY + pd.Timedelta(days=1)).date().isoformat(),
    "plan": "made-up-plan",
    "session": "X",
    "poor_steps": 1,
    "poor_part": "a made-up planner step: 1",
    "session_dates": [TODAY.date().isoformat()],
    "rung_starts": [1, 2, 3, 4],
    "max_sessions_7d": 3,
    "min_rest_days": 1,
    "review_weeks": [4, 12],
    "last_review": None,
    # Office micro-sessions offered from tomorrow on working days: rules version 4 (D109).
    "micro_from": (TODAY + pd.Timedelta(days=1)).date().isoformat(),
    "micro_days": [1, 2, 3, 4, 5],
}


def plans(tables: views.Tables, today=TODAY, planner: dict | None = None) -> list[dict]:
    """The referee's plans for today and tomorrow, made at publishing time (no record); with
    `planner`, the planner's facts from its switch date."""
    day = pd.Timestamp(today).date()
    return [
        make_plan(gather_facts(tables, d, PUBLISHED, strength=planner), RefereeSettings())
        for d in (day, day + timedelta(days=1))
    ]


def strength_block() -> dict:
    """The made-up strength plans (tests/fixtures/strength), after one made-up week of sessions
    and two micro-sessions, with two lifts moved to micro-sessions and the made-up micro list
    (D109), so every key the phone can receive is there."""
    from tests import micro_data as m
    from tests.strength_data import ids_from, logged_week
    from tests.test_strength_engine import FOLDER, S, phone_block, rated_rules

    with ids_from(0):  # the same entry ids in the shared fixture, whatever tests ran before
        history = logged_week(TODAY.date() - timedelta(days=8))
    rules = rated_rules()
    lifts = m.moved(read_lifts(FOLDER, rules, S.tier_limits()).lifts)
    day = TODAY.date() - timedelta(days=2)
    micro = [
        m.done(m.micro_entry(day, m.ranged("Lift Three", 20.0, 9, 9, kind="move", span=(9, 13)),
                             number=1)),
        m.done(m.micro_entry(TODAY.date() - timedelta(days=1), m.ranged("Item Up", 6.0, 12, 12),
                             number=2)),
    ]  # fmt: skip
    return phone_block(
        rules,
        history=history,
        as_of=TODAY.date(),
        lifts=lifts,
        micro_items=m.micro_items(lifts),
        micro=micro,
        micro_start=TODAY.date().isoformat(),
    )


@pytest.fixture(scope="module")
def full(tmp_path_factory) -> tuple[views.Tables, dict]:
    tables = athlete(tmp_path_factory.mktemp("athlete"))
    cards = plans(tables, planner=PLANNER)
    # The day before the strength planner's switch, and the switch day, which is also the
    # first day of micro-sessions (rules version 4, D109).
    assert [card["rules_version"] for card in cards] == [2, 4]
    return tables, make(tables, cards=cards, strength=strength_block())


def test_keys_are_exactly_the_listed_ones(full):
    _tables, snapshot = full
    assert key_paths(snapshot) == EXPECTED_PATHS
    assert snap.ALLOWED_PATHS == EXPECTED_PATHS


def test_no_key_names_food_weight_notes_gps_or_secrets():
    leaves = {path.split(".")[-1].removesuffix("[]") for path in EXPECTED_PATHS}
    # The two look-alikes: `key` names a 7-day item ("load", "sets"); `note` is Python's own
    # wording ("1 treadmill run without climb"), never a journal note.
    assert {k for k in leaves if FORBIDDEN_KEY.search(k)} == {"key", "note"}


def test_journal_notes_never_reach_the_snapshot(full):
    _tables, snapshot = full
    text = json.dumps(snapshot)
    assert "Slept in a hotel" not in text and "Felt fine" not in text  # made-up journal notes
    assert {s["source"] for s in snapshot["sources"]} == {"Garmin", "Workouts"}  # no food, weight


def test_same_numbers_as_the_pc_today_page(full):
    tables, snapshot = full
    view = views.today_view(tables, TODAY, CONFIG)
    assert view["night"]["date"] == snapshot["night"]["date"]
    for ours, theirs in (
        (snapshot["night"]["metrics"], view["night"]["metrics"]),
        (snapshot["whole_day"]["metrics"], view["whole_day"]["metrics"]),
        (snapshot["unfinished"]["metrics"], view["unfinished"]),
        (snapshot["window"]["items"], view["window"]["items"]),
    ):
        assert [m["text"] for m in ours] == [m["text"] for m in theirs]
        assert [m.get("wording", m.get("compare")) for m in ours] == [
            m.get("wording", m.get("compare")) for m in theirs
        ]
        for mine, pc in zip(ours, theirs, strict=True):
            if pc["value"] is not None:
                assert mine["value"] == pytest.approx(pc["value"], abs=0.005)
    assert snapshot["context"] == view["context"]
    assert snapshot["context"], "the fixture should have a flagged metric with context"
    assert snapshot["footer"] == FOOTER


def test_days_are_coach_recoverys_rows(full):
    tables, snapshot = full
    baseline = tables.get("recovery_baseline").set_index(["date", "metric"])
    assert [d["date"] for d in snapshot["days"]] == [
        (TODAY - pd.Timedelta(days=i)).date().isoformat() for i in range(14)
    ]
    for day in snapshot["days"]:
        for metric in day["metrics"]:
            row = baseline.loc[(pd.Timestamp(day["date"]), metric["metric"])]
            assert metric["text"] == _value(metric["metric"], row["value"])
            if pd.notna(row["score"]):
                assert metric["score"] == pytest.approx(row["score"], abs=0.005)
            assert metric["level"] == (None if pd.isna(row["level"]) else row["level"])


def test_sessions_of_today_and_yesterday_with_their_totals(full):
    tables, snapshot = full
    sessions = tables.get("session_load")
    for day in snapshot["sessions"]:
        part = sessions[sessions["date"] == pd.Timestamp(day["date"])]
        assert len(day["sessions"]) == len(part)
        assert day["load"] == pytest.approx(part["trimp"].sum(), abs=0.005)
        rpe = [None if pd.isna(v) else int(v) for v in part["srpe"]]
        assert [s["session_rpe"] for s in day["sessions"]] == rpe  # P2: the 0-10 rating
    assert [d["date"] for d in snapshot["sessions"]] == ["2026-11-04", "2026-11-03"]


def test_stays_under_the_size_limit_with_a_long_history(tmp_path):
    tables = athlete(tmp_path, days=900)
    snapshot = make(tables, cards=plans(tables))
    assert len(encode(snapshot)) < snap.MAX_BYTES // 2


def test_cards_hold_no_answers_notes_or_health_values(full):
    _tables, snapshot = full
    cards = json.dumps(snapshot["cards"])
    assert "Slept in a hotel" not in cards  # a made-up journal note
    for card in snapshot["cards"]:
        assert set(card) == {
            "date", "made_at", "rules_version", "cutoffs", "running", "climbing", "strength",
            "info", "footer",
        }  # fmt: skip
    assert [c["date"] for c in snapshot["cards"]] == ["2026-11-04", "2026-11-05"]


def test_without_cards_the_key_is_left_out(full):
    tables, _snapshot = full
    assert "cards" not in make(tables)  # a Worker deployed before M9 would refuse the key
    assert make(tables, cards=[])["cards"] == []


def test_old_data_keeps_its_true_dates(tmp_path):
    snapshot = make(athlete(tmp_path, data_ends_days_ago=3))
    last = (TODAY - pd.Timedelta(days=3)).date().isoformat()
    garmin = next(s for s in snapshot["sources"] if s["source"] == "Garmin")
    assert garmin["last_date"] == last
    assert snapshot["night"]["date"] == last
    assert snapshot["unfinished"]["metrics"] == []
    assert snapshot["window"]["end"] <= last
    with_values = [d for d in snapshot["days"] if any(m["value"] is not None for m in d["metrics"])]
    assert with_values[0]["date"] == last
    # Today has the made-up check-in, so its row exists, with no watch value in it.
    assert snapshot["days"][0]["date"] == TODAY.date().isoformat()
    assert all(m["value"] is None for m in snapshot["days"][0]["metrics"])


def test_missing_sources_give_empty_parts(tmp_path):
    snapshot = make(athlete(tmp_path, macrofactor=False, journal=False))
    workouts = next(s for s in snapshot["sources"] if s["source"] == "Workouts")
    assert workouts["last_date"] is None
    encode(snapshot)


def test_nothing_built_still_encodes(tmp_path):
    snapshot = make(views.Tables())
    assert snapshot["night"] is None and snapshot["days"] == [] and snapshot["sessions"] == []
    assert snapshot["window"]["items"] == []
    encode(snapshot)


def test_encode_refuses_unknown_keys_nan_and_limits(full):
    _tables, snapshot = full
    with pytest.raises(SnapshotError, match="night.notes"):
        encode({**snapshot, "night": {**snapshot["night"], "notes": "x"}})
    with pytest.raises(SnapshotError, match="finite"):
        encode({**snapshot, "schema": float("nan")})
    with pytest.raises(SnapshotError, match="longer than 500"):
        encode({**snapshot, "footer": "x" * 501})
    with pytest.raises(SnapshotError, match="list longer"):
        encode({**snapshot, "problems": ["x"] * 101})
    with pytest.raises(SnapshotError, match="bytes"):
        sources = [{"source": "y" * 500, "last_date": None, "command": "z" * 500}] * 100
        encode({**snapshot, "sources": sources, "problems": ["x" * 500] * 100})


def test_times_keep_their_offset(full):
    _tables, snapshot = full
    assert snapshot["published_at"] == "2026-11-04T07:12:00+01:00"
    assert snapshot["garmin_fetched_at"] == "2026-11-04T07:10:00+01:00"


def test_limits_equal_the_workers():
    source = WORKER_LIMITS.read_text(encoding="utf-8")
    for name in ("SCHEMA", "MAX_BYTES", "MAX_DEPTH", "MAX_ITEMS", "MAX_STRING"):
        found = re.search(rf"export const {name} = ([\d_]+);", source)
        assert found, name
        assert int(found.group(1).replace("_", "")) == getattr(snap, name), name


def test_shared_fixture_is_current(full):
    """The Worker's Today-tab tests read this file. Rewrite it with COACH_WRITE_FIXTURES=1."""
    _tables, snapshot = full
    text = json.dumps(snapshot, indent=1, ensure_ascii=False) + "\n"
    if os.environ.get("COACH_WRITE_FIXTURES") == "1":
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(text, encoding="utf-8")
    assert FIXTURE.exists(), "run once with COACH_WRITE_FIXTURES=1"
    assert json.loads(FIXTURE.read_text(encoding="utf-8")) == snapshot
