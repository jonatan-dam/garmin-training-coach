"""M6 training-load features. All inputs are small synthetic tables built here."""

from __future__ import annotations

import math
from pathlib import Path

import pandas as pd
import pytest

from coach.config import ConfigError, load_settings
from coach.features.build import FeatureInputs, build_features
from coach.features.config import LoadConfig, device_era, load_config_from
from coach.features.daily import build_daily_load
from coach.features.flags import build_daily_flags, read_injury_periods
from coach.features.sessions import SESSION_COLUMNS, build_session_load
from coach.features.strength import workout_volume
from coach.features.trimp import activity_hr_load, hr_rest_by_date
from coach.journal.store import Entry
from coach.journal.transform import build_morning, build_sessions
from coach.transform import fit, garmin
from coach.transform.macrofactor import SET_COLUMNS, WORKOUT_COLUMNS

CONFIG = LoadConfig()  # hr_max 200, fallback 60
DAY = pd.Timestamp("2026-03-10")


# --- synthetic tables -------------------------------------------------------------------


def typed(rows: list[dict], columns: dict[str, str]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=list(columns)).astype(columns)


ACTIVITY_COLUMNS = garmin.ACTIVITY_COLUMNS | garmin.ACTIVITY_DETAIL_COLUMNS


def activity(activity_id, activity_type="running", start="2026-03-10 08:00", minutes=60, **kw):
    start_local = pd.Timestamp(start)
    return {
        "activity_id": activity_id,
        "activity_type": activity_type,
        "start_utc": start_local.tz_localize("UTC"),
        "start_local": start_local,
        "utc_offset_min": 0,
        "duration_s": minutes * 60.0,
        "moving_duration_s": minutes * 60.0,
        "distance_m": kw.pop("distance_m", 10000.0),
        "elevation_gain_m": kw.pop("elevation_gain_m", 100.0),
        **kw,
    }


def activities(*rows) -> pd.DataFrame:
    return typed(list(rows), ACTIVITY_COLUMNS)


def fit_files(ids, product="fenix7_pro_solar") -> pd.DataFrame:
    rows = [{"fit_sha256": f"sha{i}", "activity_id": i, "product": product} for i in ids]
    return typed(rows, fit.FILE_COLUMNS)


def records(activity_id, start, seconds, hrs) -> pd.DataFrame:
    t0 = pd.Timestamp(start, tz="UTC")
    rows = [
        {
            "activity_id": activity_id,
            "fit_sha256": f"sha{activity_id}",
            "time_utc": t0 + pd.Timedelta(seconds=s),
            "heart_rate_bpm": hr,
        }
        for s, hr in zip(seconds, hrs, strict=True)
    ]
    return typed(rows, fit.RECORD_COLUMNS)


def steady(activity_id, start="2026-03-10 08:00", minutes=60, hr=140) -> pd.DataFrame:
    return records(activity_id, start, range(0, minutes * 60 + 1, 1), [hr] * (minutes * 60 + 1))


def wellness(start, days, rhr=50, skip=()) -> pd.DataFrame:
    """Daily wellness with a summary on every date except `skip` (all-null rows)."""
    rows = []
    skipped = {pd.Timestamp(s) for s in skip}
    for i, date in enumerate(pd.date_range(start, periods=days, freq="D")):
        row = {"calendar_date": date}
        if date not in skipped:
            row |= {"rhr_bpm": rhr(i) if callable(rhr) else rhr, "steps": 5000}
        rows.append(row)
    columns = {"calendar_date": "datetime64[us]"} | garmin.DAILY_SUMMARY_COLUMNS
    return typed(rows, columns)


def mf_workouts(*dates, minutes=50) -> pd.DataFrame:
    rows = [
        {"date": pd.Timestamp(d), "workout_index": 0, "duration_s": minutes * 60.0} for d in dates
    ]
    return typed(rows, WORKOUT_COLUMNS)


def mf_set(date, set_type="standard", weight=100.0, reps=5.0, side=None, index=0) -> dict:
    return {
        "date": pd.Timestamp(date),
        "workout_index": 0,
        "set_index": index,
        "exercise": "Squat",
        "set_type": set_type,
        "side": side,
        "weight_kg": weight,
        "reps": reps,
    }


def mf_sets(*rows) -> pd.DataFrame:
    return typed(list(rows), SET_COLUMNS)


def journal_entry(entry_id, kind, date, answers) -> Entry:
    return Entry(
        entry_id,
        source="app",
        kind=kind,
        entry_date=date,
        submitted_at_utc=f"{date}T20:00:00.000Z",
        utc_offset_min=0,
        questions_version=1,
        answers=answers,
        deleted_at_utc=None,
        seq=1,
        raw_path=None,
    )


def session_entry(entry_id, date, sport, rpe, notes=None) -> Entry:
    answers = {"sport": sport, "session_rpe": rpe, "performance": 3}
    if notes:
        answers["notes"] = notes
    return journal_entry(entry_id, "session", date, answers)


def morning_entry(entry_id, date, running="none", strength="none", illness="none") -> Entry:
    answers = {
        "recovery": 5,
        "sleep_quality": 3,
        "fatigue": 3,
        "soreness": 1,
        "stress": 3,
        "illness": illness,
        "injury_running": running,
        "injury_strength": strength,
        "saw_garmin_first": "no",
    }
    return journal_entry(entry_id, "morning", date, answers)


def sessions_for(acts, recs=None, daily=None, workouts=None, sets=None, journal=()):
    ids = list(acts["activity_id"])
    return build_session_load(
        acts,
        fit_files(ids),
        recs if recs is not None else typed([], fit.RECORD_COLUMNS),
        daily if daily is not None else wellness("2026-01-01", 120),
        workouts if workouts is not None else mf_workouts(),
        sets if sets is not None else mf_sets(),
        build_sessions(list(journal)),
        CONFIG,
    )


# --- TRIMP and zones (D35) -----------------------------------------------------------------


def test_trimp_hand_computed_with_irregular_sampling_and_gap():
    # HR_rest 50, HR_max 200 → HRr = (HR − 50) / 150.
    # t=0 HR 125 (HRr 0.5) for 30 s; t=30 HR 200 (HRr 1) for 10 s; t=40 → t=150 is a 110 s
    # gap (not counted); t=150 is the last sample (0 s).
    recs = records(1, "2026-03-10 08:00", [0, 30, 40, 150], [125, 200, 50, 125])
    row = activity_hr_load(recs, pd.Series({1: 50.0}), 200.0).iloc[0]
    expected = 0.5 * 0.5 * 0.64 * math.exp(1.92 * 0.5) + (10 / 60) * 1 * 0.64 * math.exp(1.92)
    assert row["trimp"] == pytest.approx(expected)
    assert row["hr_coverage"] == pytest.approx(1.0)
    assert row["time_in_zone_1_s"] == 30 and row["time_in_zone_5_s"] == 10
    assert row["time_in_zone_2_s"] == row["time_in_zone_3_s"] == row["time_in_zone_4_s"] == 0
    assert row["hr_above_max_s"] == 0


def test_zone_edges_belong_to_the_upper_zone():
    # HRr exactly 0.6, 0.7, 0.8, 0.9 → zones 2, 3, 4, 5 (10 s each).
    recs = records(1, DAY, [0, 10, 20, 30, 40], [140, 155, 170, 185, 50])
    row = activity_hr_load(recs, pd.Series({1: 50.0}), 200).iloc[0]
    assert [row[f"time_in_zone_{i}_s"] for i in range(1, 6)] == [0, 10, 10, 10, 10]


def test_trimp_null_below_80_percent_hr_coverage():
    recs = records(1, DAY, [0, 10, 20, 30, 40, 50], [140, None, None, 140, 140, 140])
    row = activity_hr_load(recs, pd.Series({1: 50.0}), 200).iloc[0]
    assert row["hr_coverage"] == pytest.approx(0.6)
    assert pd.isna(row["trimp"]) and pd.isna(row["time_in_zone_1_s"])


def test_hr_above_max_is_clipped_and_counted():
    recs = records(1, DAY, [0, 20, 40], [220, 220, 220])
    row = activity_hr_load(recs, pd.Series({1: 50.0}), 200).iloc[0]
    assert row["trimp"] == pytest.approx((40 / 60) * 0.64 * math.exp(1.92))
    assert row["hr_above_max_s"] == 40 and row["record_max_hr_bpm"] == 220


def test_hr_rest_uses_only_days_before_the_session():
    daily = wellness("2026-01-01", 12, rhr=lambda i: 90 if i == 10 else 50)
    rest = hr_rest_by_date(daily, 60).set_index("date")
    assert rest.loc["2026-01-11", "hr_rest_bpm"] == 50  # 90 on Jan 11 itself is not used
    assert rest.loc["2026-01-12", "hr_rest_bpm"] == 50  # median of ten 50s and one 90
    assert rest.loc["2026-01-07", "hr_rest_source"] == "fallback"  # only 6 earlier values
    assert rest.loc["2026-01-07", "hr_rest_bpm"] == 60
    assert rest.loc["2026-01-08", "hr_rest_source"] == "trailing_median"


def test_device_era_from_product():
    assert device_era("instinct_esports") == "instinct"
    assert device_era("fenix7_pro_solar") == "fenix"
    assert device_era("edge_1040") == "other"
    assert device_era(None) is None


# --- session RPE --------------------------------------------------------------------------


def test_srpe_priority_journal_then_watch_and_load_never_imputed():
    acts = activities(
        activity(1, start="2026-03-10 08:00", minutes=40, watch_rpe=5),
        activity(2, "cycling", start="2026-03-11 08:00", minutes=30, watch_rpe=4),
        activity(3, "walking", start="2026-03-12 08:00", minutes=30),
    )
    journal = [session_entry("j1", "2026-03-10", "run", 7)]
    sessions, issues = sessions_for(acts, journal=journal)
    s = sessions.set_index("activity_id")
    assert (s.loc[1, "srpe"], s.loc[1, "srpe_source"], s.loc[1, "srpe_load"]) == (7, "journal", 280)
    assert (s.loc[2, "srpe"], s.loc[2, "srpe_source"], s.loc[2, "srpe_load"]) == (4, "watch", 120)
    assert pd.isna(s.loc[3, "srpe"]) and pd.isna(s.loc[3, "srpe_load"])
    assert pd.isna(s.loc[3, "srpe_source"])
    assert s.loc[1, "journal_entry_id"] == "j1"
    assert not [i for i in issues if i["check"] == "unmatched_journal_session"]


def test_journal_matching_uses_note_times_when_several_sessions():
    acts = activities(
        activity(1, start="2026-03-10 07:00", minutes=30),
        activity(2, "trail_running", start="2026-03-10 17:30", minutes=60),
        activity(3, "hiking", start="2026-03-11 10:00", minutes=120),
    )
    journal = [
        session_entry("am", "2026-03-10", "run", 3, notes="easy, started 7:05"),
        session_entry("pm", "2026-03-10", "trail_run", 6, notes="17.30 start"),
        session_entry("hike", "2026-03-11", "hike", 4),
    ]
    sessions, issues = sessions_for(acts, journal=journal)
    s = sessions.set_index("activity_id")
    assert list(s.loc[[1, 2, 3], "journal_entry_id"]) == ["am", "pm", "hike"]
    assert all(i["check"] != "unmatched_journal_session" for i in issues)


def test_journal_entries_without_usable_time_are_reported_not_dropped():
    acts = activities(
        activity(1, start="2026-03-10 07:00"),
        activity(2, start="2026-03-10 18:00"),
    )
    journal = [
        session_entry("a", "2026-03-10", "run", 3),
        session_entry("b", "2026-03-10", "strength", 5),  # no strength session that day
    ]
    sessions, issues = sessions_for(acts, journal=journal)
    unmatched = {i["key"] for i in issues if i["check"] == "unmatched_journal_session"}
    assert unmatched == {"a", "b"}
    assert sessions["srpe"].isna().all()


# --- strength (D33, D32) --------------------------------------------------------------------


def test_strength_volume_rules():
    sets = mf_sets(
        mf_set("2026-03-10", "warm_up", 60, 5, index=0),  # excluded
        mf_set("2026-03-10", "standard", 100, 5, index=1),  # 1 set, 500 kg
        mf_set("2026-03-10", "standard", 20, 10, side="L", index=2),  # ½ set, 200 kg
        mf_set("2026-03-10", "standard", 20, 10, side="R", index=3),  # ½ set, 200 kg
        mf_set("2026-03-10", "failure", 0, 12, index=4),  # bodyweight: 1 set, 0 kg
        mf_set("2026-03-10", "standard", 0, None, index=5),  # cardio row: excluded
        mf_set("2026-03-10", "myo", 50, 8, index=6),  # 1 set, 400 kg
    )
    v = workout_volume(mf_workouts("2026-03-10"), sets).iloc[0]
    assert v["mf_working_sets"] == 4.0
    assert v["mf_tonnage_kg"] == 1300.0
    assert v["mf_bodyweight_sets"] == 1.0


def test_strength_matching_statuses():
    acts = activities(
        activity(1, "strength_training", start="2025-12-01 18:00"),  # before first MF: expected
        activity(2, "strength_training", start="2026-01-10 18:00", minutes=55),  # matched
        activity(3, "strength_training", start="2026-01-14 18:00"),  # Garmin only, reported
        activity(4, "strength_training", start="2026-01-20 08:00"),  # ambiguous (2 Garmin)
        activity(5, "strength_training", start="2026-01-20 18:00"),
    )
    workouts = mf_workouts("2026-01-07", "2026-01-10", "2026-01-20", minutes=50)
    sets = mf_sets(
        mf_set("2026-01-07"), mf_set("2026-01-10", weight=80), mf_set("2026-01-20", weight=90)
    )
    daily = wellness("2025-11-01", 90)
    sessions, issues = sessions_for(acts, daily=daily, workouts=workouts, sets=sets)
    s = sessions.set_index("session_id")
    assert s.loc["garmin:1", "strength_match"] == "garmin_only"
    matched = s.loc["garmin:2"]
    assert matched["strength_match"] == "matched" and matched["mf_matched"]
    assert matched["mf_tonnage_kg"] == 400 and matched["duration_s"] == 55 * 60
    mf_only = s.loc["mf:2026-01-07:0"]
    assert mf_only["strength_match"] == "mf_only" and mf_only["duration_s"] == 50 * 60
    assert pd.isna(mf_only["trimp"]) and pd.isna(mf_only["start_utc"])
    ambiguous = s.loc["mf:2026-01-20:0"]
    assert ambiguous["strength_match"] == "ambiguous" and pd.isna(ambiguous["duration_s"])
    assert ambiguous["mf_tonnage_kg"] == 450
    assert pd.isna(s.loc["garmin:4", "mf_tonnage_kg"])
    checks = {(i["check"], i["key"]) for i in issues}
    assert ("garmin_only_strength", "2026-01-14") in checks
    assert ("ambiguous_strength_date", "2026-01-20") in checks
    assert ("garmin_only_strength", "2025-12-01") not in checks


# --- daily load and rolling features (D34) -------------------------------------------------


def run_sessions(days: dict[str, float]) -> pd.DataFrame:
    """Minimal session_load rows: one run per date with the given TRIMP."""
    rows = [
        {
            "session_id": f"s{date}",
            "date": pd.Timestamp(date),
            "sport_group": "run",
            "duration_s": 3600.0,
            "distance_m": 10000.0,
            "elevation_gain_m": 100.0,
            "trimp": trimp,
        }
        for date, trimp in days.items()
    ]
    return typed(rows, SESSION_COLUMNS)


def test_rest_day_is_zero_and_unobserved_day_is_null():
    daily = wellness("2026-03-01", 5, skip=["2026-03-03", "2026-03-05"])
    sessions = run_sessions({"2026-03-01": 50.0, "2026-03-05": 40.0})
    d = build_daily_load(sessions, daily).set_index("date")
    assert d.loc["2026-03-02", "run_trimp"] == 0 and d.loc["2026-03-02", "total_sessions"] == 0
    assert d.loc["2026-03-02", "run_srpe_load"] == 0  # no sessions → nothing lacks RPE
    assert pd.isna(d.loc["2026-03-03", "run_trimp"]) and not d.loc["2026-03-03", "observed"]
    # Not a watch day, but a session exists → observed.
    assert d.loc["2026-03-05", "observed"] and d.loc["2026-03-05", "run_trimp"] == 40
    assert pd.isna(d.loc["2026-03-05", "run_srpe_load"])  # a session without RPE
    assert d.loc["2026-03-05", "run_all_distance_m"] == 10000


def test_rolling_window_boundaries_and_coverage_threshold():
    daily = wellness("2026-03-01", 40)
    trimps = {f"2026-03-{d:02d}": float(d) for d in range(1, 29)}
    d = build_daily_load(run_sessions(trimps), daily).set_index("date")
    # 7-day window of Mar 10 = Mar 4..10 (includes D, excludes D−7).
    assert d.loc["2026-03-10", "total_trimp_7d"] == sum(range(4, 11))
    assert d.loc["2026-03-10", "run_all_trimp_7d"] == sum(range(4, 11))
    assert d.loc["2026-03-28", "total_trimp_28d"] == sum(range(1, 29))
    assert pd.isna(d.loc["2026-03-23", "total_trimp_28d"])  # 23 observed days < 24
    assert d.loc["2026-03-24", "total_trimp_28d"] == sum(range(1, 25))  # 24 ≥ 24
    assert pd.isna(d.loc["2026-03-05", "total_trimp_7d"])  # 5 observed days < 6
    assert d.loc["2026-03-06", "total_trimp_7d"] == sum(range(1, 7))  # 6 ≥ 6
    assert d.loc["2026-03-10", "run_trimp_share_7d"] == 1.0
    assert d.loc["2026-03-28", "trimp_7_28_ratio"] == pytest.approx(
        sum(range(22, 29)) / (sum(range(1, 29)) / 4)
    )
    assert d.loc["2026-03-10", "run_all_longest_s_7d"] == 3600


def test_missing_days_make_window_null():
    daily = wellness("2026-03-01", 20, skip=["2026-03-08", "2026-03-09"])
    d = build_daily_load(run_sessions({"2026-03-01": 10.0}), daily).set_index("date")
    assert d.loc["2026-03-10", "days_covered_7"] == 5
    assert pd.isna(d.loc["2026-03-10", "total_trimp_7d"])
    assert d.loc["2026-03-15", "days_covered_7"] == 6
    assert d.loc["2026-03-15", "total_trimp_7d"] == 0


def test_no_rolling_feature_uses_data_after_the_date():
    daily = wellness("2026-03-01", 60)
    base = {f"2026-03-{d:02d}": 10.0 * d for d in range(1, 31)}
    changed = base | {"2026-03-21": 999.0, "2026-03-25": 5.0, "2026-04-10": 77.0}
    a = build_daily_load(run_sessions(base), daily)
    b = build_daily_load(run_sessions(changed), daily)
    cutoff = pd.Timestamp("2026-03-20")
    pd.testing.assert_frame_equal(
        a[a["date"] <= cutoff].reset_index(drop=True), b[b["date"] <= cutoff].reset_index(drop=True)
    )


def test_strength_volume_unknown_on_garmin_only_days():
    acts = activities(
        activity(1, "strength_training", start="2026-01-10 18:00"),
        activity(2, "strength_training", start="2026-01-12 18:00"),
    )
    workouts = mf_workouts("2026-01-10")
    sets = mf_sets(mf_set("2026-01-10", weight=100, reps=5))
    daily = wellness("2026-01-01", 30)
    sessions, _ = sessions_for(acts, daily=daily, workouts=workouts, sets=sets)
    d = build_daily_load(sessions, daily).set_index("date")
    assert d.loc["2026-01-10", "strength_working_sets"] == 1
    assert d.loc["2026-01-10", "strength_tonnage_kg"] == 500
    assert pd.isna(d.loc["2026-01-12", "strength_working_sets"])
    assert d.loc["2026-01-11", "strength_working_sets"] == 0
    assert pd.isna(d.loc["2026-01-15", "strength_working_sets_7d"])  # window holds Jan 12


# --- injury and illness flags (D36) ----------------------------------------------------------


def test_flags_journal_wins_and_unknown_is_null(tmp_path):
    csv = tmp_path / "injury_periods.csv"
    csv.write_text(
        "start,end,affects,level,note\n"
        "2026-03-01,2026-03-05,running,limits,calf\n"
        "2026-03-04,2026-03-06,both,prevents,flu-ish\n"
        "2026-03-09,bad-date,running,limits,\n"
        "2026-03-09,2026-03-10,knee,limits,\n",
        encoding="utf-8",
    )
    periods, issues = read_injury_periods(csv)
    assert len(periods) == 2 and [i["key"] for i in issues] == ["4", "5"]
    morning = build_morning([morning_entry("m1", "2026-03-05", running="niggle")])
    dates = pd.date_range("2026-03-01", "2026-03-08")
    f = build_daily_flags(dates, morning, periods).set_index("date")
    assert f.loc["2026-03-01", "injury_running"] == "limits"
    assert pd.isna(f.loc["2026-03-01", "injury_strength"])  # running-only period
    assert f.loc["2026-03-04", "injury_running"] == "prevents"  # more severe overlap wins
    assert f.loc["2026-03-05", "injury_running"] == "niggle"  # journal wins
    assert f.loc["2026-03-05", "flag_source"] == "journal"
    assert f.loc["2026-03-05", "illness"] == "none"
    assert f.loc["2026-03-06", "injury_strength"] == "prevents"
    assert pd.isna(f.loc["2026-03-08", "injury_running"])
    assert pd.isna(f.loc["2026-03-08", "flag_source"])


def test_missing_periods_file_is_empty(tmp_path):
    periods, issues = read_injury_periods(tmp_path / "nope.csv")
    assert periods.empty and issues == []


# --- everything optional, config -------------------------------------------------------------


def test_features_without_macrofactor_journal_or_periods():
    acts = activities(
        activity(1, start="2026-03-10 08:00", minutes=60),
        activity(2, "strength_training", start="2026-03-11 18:00", minutes=45),
        activity(3, "kitesurfing_made_up", start="2026-03-12 18:00"),
    )
    recs = pd.concat([steady(1, "2026-03-10 08:00", 60), steady(2, "2026-03-11 18:00", 45, hr=110)])
    empty_periods, _ = read_injury_periods(Path("does-not-exist.csv"))
    inputs = FeatureInputs(
        wellness("2026-01-01", 100),
        acts,
        fit_files([1, 2, 3]),
        recs,
        mf_workouts(),
        mf_sets(),
        build_morning([]),
        build_sessions([]),
        empty_periods,
    )
    out = build_features(inputs, CONFIG)
    s = out.session_load.set_index("activity_id")
    assert s.loc[1, "trimp"] > 0 and s.loc[1, "device_era"] == "fenix"
    assert s.loc[2, "strength_match"] == "garmin_only" and pd.isna(s.loc[2, "mf_working_sets"])
    assert s["srpe"].isna().all()
    assert s.loc[3, "sport_group"] == "other"
    assert ("unknown_activity_type", "kitesurfing_made_up") in {
        (i["check"], i["key"]) for i in out.issues
    }
    assert out.daily_flags["flag_source"].isna().all()
    assert not [i for i in out.issues if i["check"] == "garmin_only_strength"]


def test_load_config_from_toml(tmp_path, settings):
    path = tmp_path / "config.toml"
    path.write_text(
        f"data_dir = '{settings.data_dir.as_posix()}'\ndb_dir = '{settings.db_dir.as_posix()}'\n"
        "[load]\nhr_max = 190\n[load.sport_groups]\nrock_climbing = 'climb'\n",
        encoding="utf-8",
    )
    loaded = load_settings(path).load
    assert loaded.hr_max == 190 and loaded.hr_rest_fallback == 60
    assert loaded.group_of("rock_climbing") == "climb" and loaded.group_of("running") == "run"
    path.write_text(path.read_text().replace("'climb'", "'climbs'"), encoding="utf-8")
    with pytest.raises(ConfigError, match="unknown groups"):
        load_settings(path)


def test_default_config_without_load_table():
    assert load_config_from(None) == LoadConfig()
