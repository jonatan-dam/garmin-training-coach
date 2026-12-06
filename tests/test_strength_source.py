"""M15 stage 3 (D103, acceptance 10): from the strength planner's switch the app's log is the
strength-set source for M6's volume and M8's tonnage by region, on the dates it has, with
MacroFactor's export before it and on dates the log lacks. Log sessions match Garmin's strength
activities by time, not by date (D109 amends D32), so two sessions on one date are not
"several workouts". Made-up data only."""

from __future__ import annotations

from dataclasses import replace

import pandas as pd

from coach.features.daily import build_daily_load
from coach.features.sessions import build_session_load
from coach.features.strength import LOG_MATCH_WINDOW, log_volume
from coach.journal.store import Entry, JournalStore
from coach.journal.transform import build_sessions
from coach.pipeline import STRENGTH_LOG_NAME, rebuild, rebuild_journal
from coach.storage.catalog import Catalog
from coach.strength.log import LiftDone, SessionDone, SetDone, log_table
from coach.strength.store import StrengthStore
from coach.transform import fit
from tests.test_exercises import exercise_table, weights
from tests.test_features import (
    CONFIG,
    activities,
    activity,
    fit_files,
    mf_set,
    mf_sets,
    mf_workouts,
    typed,
    wellness,
)

SWITCH = pd.Timestamp("2026-12-01")
DAILY = wellness("2026-11-01", 60)


def lift(name: str, *sets: tuple[float | None, int, str | None]) -> LiftDone:
    """A lift as logged: sets of (kg, reps, "HH:MM" or None), the first one its RM."""
    done = tuple(
        SetDone("follow" if i else "rm", kg, reps, "easy" if i else "middle", at=clock)
        for i, (kg, reps, clock) in enumerate(sets)
    )
    return LiftDone(name, 2, 0, "middle", None, 5, None, 4, 5, "usual", "done", done)


def logged(entry_id: str, day: str, *lifts: LiftDone, started: str | None = None) -> SessionDone:
    """A made-up session of the log; set times are "HH:MM" on `day` (UTC, as the activities)."""

    def at(clock: str | None) -> str | None:
        return None if clock is None else f"{day}T{clock}:00Z"

    timed = tuple(replace(x, sets=tuple(replace(s, at=at(s.at)) for s in x.sets)) for x in lifts)
    return SessionDone(
        entry_id=entry_id,
        date=day,
        submitted_at=f"{day}T21:00:00Z",
        session="A",
        mode="live",
        rung=0,
        steps=0,
        leg="no",
        parts=(),
        plan=None,
        lifts=timed,
        started_at=at(started),
    )


def strength(activity_id: int, start: str, minutes: int = 60) -> dict:
    return activity(activity_id, "strength_training", start=start, minutes=minutes)


def sessions_with(acts, log, workouts=None, sets=None, since=SWITCH, **kw):
    ids = list(acts["activity_id"])
    return build_session_load(
        acts,
        fit_files(ids),
        typed([], fit.RECORD_COLUMNS),
        DAILY,
        workouts if workouts is not None else mf_workouts(),
        sets if sets is not None else mf_sets(),
        build_sessions([]),
        CONFIG,
        kw.get("exercises"),
        kw.get("daily_weight"),
        log_table(list(log)),
        since,
    )


# --- the log's volume (D33 and D50 applied to the log) -----------------------------------------


def test_the_logs_volume_follows_macrofactors_rules():
    """Every logged set is a working set; no added load is a bodyweight set; the times come
    from the taps; a card logged afterwards has none."""
    log = log_table(
        [
            logged(
                "e1",
                "2026-12-02",
                lift("Squat", (100.0, 5, "18:10"), (100.0, 5, "18:15")),
                lift("Pull-Up", (None, 8, "18:30"), (10.0, 6, "18:40")),
                started="18:00",
            ),
            logged("e2", "2026-12-03", lift("Bench", (60.0, 10, None))),
        ]
    )
    found = log_volume(log).set_index("entry_id")
    first = found.loc["e1"]
    assert (first["mf_working_sets"], first["mf_bodyweight_sets"]) == (4.0, 1.0)
    assert first["mf_tonnage_kg"] == first["mf_tonnage_logged_kg"] == 1060.0
    assert pd.isna(first["mf_tonnage_lower_kg"])  # no exercise list: the split is unknown
    assert first["first_utc"] == pd.Timestamp("2026-12-02 18:00", tz="UTC")
    assert first["last_utc"] == pd.Timestamp("2026-12-02 18:40", tz="UTC")
    assert first["log_duration_s"] == 40 * 60
    card = found.loc["e2"]
    assert pd.isna(card["first_utc"]) and pd.isna(card["log_duration_s"])
    assert card["mf_tonnage_kg"] == 600.0

    listed = exercise_table(
        {"exercise": "Squat", "region": "lower"},
        {"exercise": "Pull-Up", "region": "upper", "calisthenics": True, "body_weight_share": 0.9},
    )
    split = log_volume(log, listed, weights(("2026-11-30", 80.0))).set_index("entry_id")
    first = split.loc["e1"]
    assert first["mf_tonnage_lower_kg"] == 1000.0
    assert first["mf_tonnage_upper_kg"] == 576.0 + 492.0  # (0 + 0.9 x 80) x 8, (10 + 72) x 6
    assert first["mf_tonnage_kg"] == 2068.0 and first["mf_tonnage_logged_kg"] == 1060.0
    assert split.loc["e2", "mf_tonnage_upper_kg"] == 600.0  # not listed: placed by its name


def test_a_session_without_a_start_tap_starts_at_its_first_set():
    log = log_table(
        [logged("e1", "2026-12-02", lift("Squat", (100.0, 5, "18:10"), (100.0, 5, "18:20")))]
    )
    found = log_volume(log).iloc[0]
    assert found["first_utc"] == pd.Timestamp("2026-12-02 18:10", tz="UTC")
    assert found["log_duration_s"] == 600
    one = log_volume(log_table([logged("e2", "2026-12-02", lift("Squat", (100.0, 5, "18:10")))]))
    assert pd.isna(one["log_duration_s"].iloc[0])  # one tap: no duration


# --- matching by time (D109 amends D32 for log sessions) ---------------------------------------


def by_time():
    acts = activities(
        strength(1, "2026-12-02 17:45"),  # 10 min before the main session's start
        strength(2, "2026-12-02 12:01"),  # in the short session
        strength(3, "2026-12-03 19:00"),  # no log session at that time
        strength(4, "2026-12-04 10:10"),  # inside two sessions' windows
        strength(5, "2026-12-05 07:45"),  # exactly 15 min before the start: matched
        strength(6, "2026-12-06 07:44:59"),  # a second earlier: not
        strength(7, "2026-12-07 16:55"),
        strength(8, "2026-12-07 07:00"),  # left for the card logged afterwards
        activity(9, "running", start="2026-12-02 07:00"),
    )
    log = [
        logged(
            "main",
            "2026-12-02",
            lift("Squat", (100.0, 5, "18:05"), (100.0, 5, "18:50")),
            started="17:55",
        ),
        logged(
            "short",
            "2026-12-02",
            lift("Plank", (None, 30, "12:02"), (None, 30, "12:08")),
            started="12:00",
        ),
        logged(
            "alone",
            "2026-12-03",
            lift("Squat", (90.0, 5, "07:05"), (90.0, 5, "07:30")),
            started="07:00",
        ),
        logged(
            "a",
            "2026-12-04",
            lift("Squat", (80.0, 5, "10:05"), (80.0, 5, "10:20")),
            started="10:00",
        ),
        logged(
            "b",
            "2026-12-04",
            lift("Bench", (50.0, 5, "10:25"), (50.0, 5, "10:40")),
            started="10:20",
        ),
        logged("edge", "2026-12-05", lift("Squat", (70.0, 5, "08:10")), started="08:00"),
        logged("late", "2026-12-06", lift("Squat", (70.0, 5, "08:10")), started="08:00"),
        logged(
            "timed",
            "2026-12-07",
            lift("Squat", (60.0, 5, "17:10"), (60.0, 5, "17:40")),
            started="17:00",
        ),
        logged("card", "2026-12-07", lift("Bench", (40.0, 10, None))),
    ]
    return sessions_with(acts, log)


def test_two_sessions_on_one_date_each_match_their_own_activity():
    sessions, issues = by_time()
    s = sessions.set_index("session_id")
    for activity_id, entry_id, tonnage in ((1, "main", 1000.0), (2, "short", 0.0)):
        row = s.loc[f"garmin:{activity_id}"]
        assert row["strength_match"] == "matched" and row["strength_source"] == "log"
        assert row["log_entry_id"] == entry_id and not row["mf_matched"]
        assert row["mf_tonnage_kg"] == tonnage and row["duration_s"] == 3600  # the watch's
    assert s.loc["garmin:2", "mf_bodyweight_sets"] == 2.0
    assert not any(i["key"] == "2026-12-02" for i in issues)  # not "several workouts"
    assert pd.isna(s.loc["garmin:9", "strength_source"]) and pd.isna(
        s.loc["garmin:9", "strength_match"]
    )


def test_a_log_session_the_watch_did_not_record_is_log_only_and_not_flagged():
    sessions, issues = by_time()
    s = sessions.set_index("session_id")
    alone = s.loc["log:alone"]
    assert alone["strength_match"] == "log_only" and alone["strength_source"] == "log"
    assert alone["start_utc"] == pd.Timestamp("2026-12-03 07:00", tz="UTC")
    assert pd.isna(alone["start_local"]) and pd.isna(alone["activity_id"])
    assert alone["duration_s"] == 30 * 60 and alone["mf_tonnage_kg"] == 900.0
    assert alone["sport_group"] == "strength" and pd.isna(alone["trimp"])
    assert s.loc["garmin:3", "strength_match"] == "garmin_only"
    flagged = {(i["check"], i["key"]): i for i in issues}
    assert "at its time" in flagged[("garmin_only_strength", "2026-12-03")]["detail"]
    assert not any(i["key"].startswith("log:") for i in issues)


def test_one_activity_inside_two_windows_is_ambiguous_and_counted_once():
    sessions, issues = by_time()
    s = sessions.set_index("session_id")
    for entry_id, tonnage in (("a", 800.0), ("b", 500.0)):
        row = s.loc[f"log:{entry_id}"]
        assert row["strength_match"] == "ambiguous" and row["mf_tonnage_kg"] == tonnage
        assert pd.isna(row["duration_s"])  # the Garmin session carries the time
    assert s.loc["garmin:4", "strength_match"] == "ambiguous"
    assert pd.isna(s.loc["garmin:4", "mf_tonnage_kg"]) and pd.isna(
        s.loc["garmin:4", "log_entry_id"]
    )
    flagged = {(i["check"], i["key"]): i for i in issues}
    assert flagged[("ambiguous_strength_time", "2026-12-04")]["value"] == "2 log / 1 Garmin"


def test_the_window_is_15_minutes_either_side():
    assert LOG_MATCH_WINDOW == pd.Timedelta(minutes=15)
    sessions, issues = by_time()
    s = sessions.set_index("session_id")
    assert s.loc["garmin:5", "log_entry_id"] == "edge"
    assert s.loc["garmin:6", "strength_match"] == "garmin_only"
    assert s.loc["log:late", "strength_match"] == "log_only"
    after = sessions_with(
        activities(strength(1, "2026-12-02 18:25")),
        [logged("e", "2026-12-02", lift("Squat", (60.0, 5, "18:10")), started="18:00")],
    )[0].set_index("session_id")
    assert after.loc["garmin:1", "log_entry_id"] == "e"  # 15 min after the last set


def test_a_card_logged_afterwards_takes_the_dates_free_activity():
    sessions, _ = by_time()
    s = sessions.set_index("session_id")
    assert s.loc["garmin:7", "log_entry_id"] == "timed"
    assert s.loc["garmin:8", "log_entry_id"] == "card"
    assert s.loc["garmin:8", "mf_tonnage_kg"] == 400.0
    assert not any(sid.startswith("log:") and "card" in sid for sid in s.index)


# --- the source by date ------------------------------------------------------------------------


def mixed(since=SWITCH):
    acts = activities(
        strength(1, "2026-11-28 18:00"),  # before the switch: MacroFactor
        strength(2, "2026-12-02 17:55"),  # the log's date: the log
        strength(3, "2026-12-03 18:00"),  # a date the log lacks: MacroFactor
    )
    workouts = mf_workouts("2026-11-28", "2026-12-02", "2026-12-03")
    sets = mf_sets(
        mf_set("2026-11-28", weight=50.0),
        mf_set("2026-12-02", weight=60.0),
        mf_set("2026-12-03", weight=70.0),
    )
    log = [
        logged("before", "2026-11-29", lift("Squat", (100.0, 5, "18:10")), started="18:00"),
        logged("after", "2026-12-02", lift("Squat", (100.0, 5, "18:10")), started="18:00"),
    ]
    return sessions_with(acts, log, workouts, sets, since)


def test_macrofactor_before_the_switch_and_on_dates_the_log_lacks():
    sessions, issues = mixed()
    s = sessions.set_index("session_id")
    assert s.loc["garmin:1", "strength_source"] == "macrofactor" and s.loc["garmin:1", "mf_matched"]
    assert s.loc["garmin:1", "mf_tonnage_kg"] == 250.0
    assert (
        s.loc["garmin:2", "strength_source"] == "log"
        and s.loc["garmin:2", "mf_tonnage_kg"] == 500.0
    )
    assert s.loc["garmin:3", "strength_source"] == "macrofactor"
    assert s.loc["garmin:3", "mf_tonnage_kg"] == 350.0
    # MacroFactor's workout on the log's date is not counted twice, and a log session before
    # the switch is not read.
    assert set(s.index) == {"garmin:1", "garmin:2", "garmin:3"}
    assert {i["check"] for i in issues} == {"no_trimp"}  # no heart rate in made-up activities


def test_before_the_switch_the_log_is_not_read():
    sessions, issues = mixed(since=None)
    s = sessions.set_index("session_id")
    assert s.loc["garmin:2", "strength_source"] == "macrofactor"
    assert s.loc["garmin:2", "mf_tonnage_kg"] == 300.0
    assert s["log_entry_id"].isna().all()
    without = build_session_load(
        activities(
            strength(1, "2026-11-28 18:00"),
            strength(2, "2026-12-02 17:55"),
            strength(3, "2026-12-03 18:00"),
        ),
        fit_files([1, 2, 3]),
        typed([], fit.RECORD_COLUMNS),
        DAILY,
        mf_workouts("2026-11-28", "2026-12-02", "2026-12-03"),
        mf_sets(
            mf_set("2026-11-28", weight=50.0),
            mf_set("2026-12-02", weight=60.0),
            mf_set("2026-12-03", weight=70.0),
        ),
        build_sessions([]),
        CONFIG,
    )
    pd.testing.assert_frame_equal(sessions, without[0])
    assert issues == without[1]


def test_garmin_strength_after_the_switch_with_no_session_is_flagged_against_the_log():
    acts = activities(strength(1, "2026-12-04 18:00"), strength(2, "2026-12-09 18:00"))
    log = [
        logged("e1", "2026-12-02", lift("Squat", (100.0, 5, "18:10")), started="18:00"),
        logged("e2", "2026-12-06", lift("Squat", (100.0, 5, "18:10")), started="18:00"),
    ]
    _sessions, issues = sessions_with(acts, log)
    flagged = {(i["check"], i["key"]): i["detail"] for i in issues}
    assert "strength log or MacroFactor" in flagged[("garmin_only_strength", "2026-12-04")]
    assert ("garmin_only_strength", "2026-12-09") not in flagged  # after the log's last date


def test_the_days_volume_counts_the_logs_sets():
    sessions, _ = mixed()
    days = build_daily_load(sessions, DAILY).set_index("date")
    assert days.loc["2026-12-02", "strength_working_sets"] == 1.0
    assert days.loc["2026-12-02", "strength_tonnage_kg"] == 500.0
    assert days.loc["2026-11-29", "strength_working_sets"] == 0.0  # before the switch: not read


def test_the_logs_lifts_are_checked_against_the_exercise_list():
    listed = exercise_table({"exercise": "Squat", "region": "lower"})
    _sessions, issues = sessions_with(
        activities(),
        [logged("e1", "2026-12-02", lift("Mystery Lift", (50.0, 5, "18:10")), started="18:00")],
        exercises=listed,
    )
    assert ("unreviewed_exercise", "Mystery Lift") in {(i["check"], i["key"]) for i in issues}


# --- the rebuild (acceptance 10) ---------------------------------------------------------------


def entry_of(found: SessionDone, seq: int) -> Entry:
    answers = found.as_dict()
    for key in ("entry_id", "date", "submitted_at"):
        answers.pop(key)
    answers["format"] = 1
    if found.started_at:
        answers["started_at"] = found.started_at
    return Entry(
        id=found.entry_id,
        source="app",
        kind="strength",
        entry_date=found.date,
        submitted_at_utc=found.submitted_at,
        utc_offset_min=0,
        questions_version=3,
        answers=answers,
        deleted_at_utc=None,
        seq=seq,
        raw_path=None,
    )


def test_rebuild_reads_the_log_from_the_recorded_switch_and_reproduces_identical_parquet(settings):
    made = [
        logged(
            "00000000-0000-4000-8000-00000000a001",
            "2026-12-02",
            lift("Squat", (100.0, 5, "18:10"), (100.0, 5, "18:20")),
            started="18:00",
        ),
        logged(
            "00000000-0000-4000-8000-00000000a002", "2026-12-03", lift("Bench", (40.0, 8, None))
        ),
    ]
    with JournalStore(settings.journal_db_path) as journal:
        journal.apply([entry_of(s, i + 1) for i, s in enumerate(made)], "app", 2)

    def build() -> dict[str, bytes]:
        with Catalog(settings.catalog_path) as catalog:
            rebuild(settings, catalog)
        rebuild_journal(settings)
        return {p.name: p.read_bytes() for p in settings.processed_dir.glob("*.parquet")}

    before = build()  # no switch recorded: the log is not the source yet
    assert not settings.strength_db_path.exists()  # and reading made no store
    table = pd.read_parquet(settings.processed_dir / "session_load.parquet")
    assert table.empty
    log = pd.read_parquet(settings.processed_dir / STRENGTH_LOG_NAME)
    assert log["started_at_utc"].notna().sum() == 2  # one per set of the timed session

    with StrengthStore(settings.strength_db_path) as store:
        store.add_switch("2026-12-01T07:00:00+01:00", "live", "2026-12-01")
    first = build()
    assert first != before
    table = pd.read_parquet(settings.processed_dir / "session_load.parquet")
    assert sorted(table["session_id"]) == [f"log:{s.entry_id}" for s in made]
    assert set(table["strength_match"]) == {"log_only"}
    assert table["mf_tonnage_kg"].sum() == 1000.0 + 320.0
    for path in settings.processed_dir.glob("*.parquet"):
        path.unlink()
    assert build() == first
