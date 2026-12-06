"""A made-up athlete for the dashboard's tests and its build check. NOTHING HERE IS REAL.

`write_processed` builds the processed tables with the project's own feature code, from synthetic
inputs: about 14 months with a device switch, gaps, a treadmill run, Garmin-only strength
sessions, an injury period and a stale food log. Options remove sources for the empty states.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from coach.config import Settings
from coach.features.build import FEATURE_TABLE_FILES, FeatureInputs, build_features
from coach.features.config import LoadConfig, RecoveryConfig
from coach.features.exercises import COLUMNS as EXERCISE_COLUMNS
from coach.features.exercises import FILE_COLUMNS as EXERCISE_FILE_COLUMNS
from coach.features.nutrition import build_nutrition_features
from coach.features.weight import build_weight_features
from coach.journal.store import Entry
from coach.journal.transform import build_morning, build_sessions
from coach.storage.parquet_io import write_parquet
from coach.transform import fit, garmin
from coach.transform.coverage import build_coverage
from coach.transform.macrofactor import (
    EXPORT_CHANGES_COLUMNS,
    MUSCLE_SET_COLUMNS,
    NUTRITION_COLUMNS,
    SET_COLUMNS,
    WORKOUT_COLUMNS,
)
from coach.transform.weight import DAILY_BODY_WEIGHT_COLUMNS
from coach.validate.checks import validation_report

WELLNESS_COLUMNS = {"calendar_date": "datetime64[us]"} | garmin.DAILY_SUMMARY_COLUMNS
WELLNESS_COLUMNS |= garmin.SLEEP_COLUMNS | garmin.HRV_COLUMNS
ACTIVITY_COLUMNS = garmin.ACTIVITY_COLUMNS | garmin.ACTIVITY_DETAIL_COLUMNS
INSTINCT, FENIX = "instinct_esports", "fenix7_pro_solar"
MUSCLES = ("Quads", "Glutes", "Chest", "Upper Back", "Lats", "Biceps", "Triceps", "Abs")
EXERCISES = {
    "Back Squat": ("lower", False, None, 100.0, 5.0),
    "Bench Press": ("upper", False, None, 70.0, 8.0),
    "Barbell Row": ("upper", False, None, 60.0, 10.0),
    "Pull-Up": ("upper", True, 0.9, 0.0, 8.0),
    "Hanging Leg Raise": ("other", False, None, 0.0, 12.0),
}


def typed(rows, columns: dict[str, str]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=list(columns)).astype(columns)


def _wellness(dates: pd.DatetimeIndex, rng, gap: tuple[int, int] | None) -> pd.DataFrame:
    n = len(dates)
    drift = np.cumsum(rng.normal(0, 0.15, n))
    df = pd.DataFrame(
        {
            "calendar_date": dates,
            "hrv_last_night_avg": np.round(60 + drift + rng.normal(0, 7, n)),
            "rhr_bpm": np.round(55 - drift / 3 + rng.normal(0, 2.5, n)),
            "sleep_s": np.round(25500 + rng.normal(0, 2700, n)),
            "stress_avg": np.round(28 + rng.normal(0, 6, n)),
            "body_battery_max": np.clip(np.round(78 + rng.normal(0, 9, n)), 5, 100),
            "steps": np.round(8000 + rng.normal(0, 2000, n)),
        }
    )
    df["hrv_status"] = "BALANCED"
    if gap:  # nights without HRV stay missing
        df.loc[df.index[gap[0] : gap[1]], ["hrv_last_night_avg", "hrv_status"]] = None
    return df.reindex(columns=list(WELLNESS_COLUMNS)).astype(WELLNESS_COLUMNS)


def _sessions_plan(dates: pd.DatetimeIndex, rng) -> list[tuple]:
    """(date, type, minutes, km, climb m, HR) per planned activity."""
    plan = []
    for i, day in enumerate(dates):
        weekday = day.weekday()
        if weekday in (0, 3):
            plan.append((day, "strength_training", 45, None, None, 118))
        if weekday == 1 and rng.random() < 0.75:
            kind = "treadmill_running" if i % 37 == 0 else "running"
            km = float(rng.uniform(5, 12))
            climb = 0.0 if kind == "treadmill_running" else float(rng.uniform(20, 200))
            plan.append((day, kind, km * 6, km, climb, 150))
        if weekday == 5 and rng.random() < 0.7:
            km = float(rng.uniform(10, 24))
            kind = "trail_running" if i % 5 == 0 else "running"
            plan.append((day, kind, km * 6.5, km, float(rng.uniform(100, 700)), 148))
        if weekday == 6:
            if rng.random() < 0.3:
                plan.append((day, "hiking", 150, 9.0, 400.0, 105))
            elif rng.random() < 0.5:
                plan.append((day, "walking", 60, 5.0, 30.0, 95))
        if weekday == 2 and rng.random() < 0.3:
            plan.append((day, "indoor_cardio", 35, None, None, 135))
        if weekday == 4 and rng.random() < 0.2:
            plan.append((day, "cycling", 70, 25.0, 150.0, 125))
        if weekday == 2 and i % 11 == 0:
            plan.append((day, "bouldering", 75, None, None, 112))
    return plan


def _activities(plan, rng, switch: pd.Timestamp):
    rows, files, records = [], [], []
    for number, (day, kind, minutes, km, climb, hr) in enumerate(plan, start=1):
        start = pd.Timestamp(day) + pd.Timedelta(hours=17)
        rows.append(
            {
                "activity_id": number,
                "activity_type": kind,
                "start_utc": start.tz_localize("UTC"),
                "start_local": start,
                "utc_offset_min": 0,
                "end_utc": (start + pd.Timedelta(minutes=minutes)).tz_localize("UTC"),
                "duration_s": minutes * 60.0,
                "moving_duration_s": minutes * 60.0,
                "distance_m": None if km is None else km * 1000.0,
                "elevation_gain_m": climb,
                "garmin_training_load": float(minutes * 2) if start >= switch else None,
                "watch_rpe": 6 if (start >= switch and number % 6 == 0) else None,
                "has_details": True,
                "manual_activity": False,
            }
        )
        files.append(
            {
                "fit_sha256": f"sha{number}",
                "origin": "api",
                "activity_id": number,
                "product": FENIX if start >= switch else INSTINCT,
                "start_utc": start.tz_localize("UTC"),
            }
        )
        seconds = np.arange(0, int(minutes * 60), 30)
        heart = np.round(hr + rng.normal(0, 6, len(seconds)))
        records.append(
            pd.DataFrame(
                {
                    "activity_id": number,
                    "fit_sha256": f"sha{number}",
                    "time_utc": start.tz_localize("UTC") + pd.to_timedelta(seconds, unit="s"),
                    "heart_rate_bpm": heart,
                }
            )
        )
    activities = typed(rows, ACTIVITY_COLUMNS).sort_values("start_utc", ignore_index=True)
    fit_files = typed(files, fit.FILE_COLUMNS)
    record_table = pd.concat(records, ignore_index=True).reindex(columns=list(fit.RECORD_COLUMNS))
    return activities, fit_files, record_table.astype(fit.RECORD_COLUMNS)


def _strength(plan, today: pd.Timestamp, last_export: pd.Timestamp):
    """MacroFactor workouts on the strength dates from a first date up to the last export."""
    first = today - pd.Timedelta(days=250)
    dates = [p[0] for p in plan if p[1] == "strength_training" and first <= p[0] <= last_export]
    workouts, sets, muscles = [], [], []
    export = last_export + pd.Timedelta(hours=20)
    for number, day in enumerate(dates):
        if number % 9 == 8:  # a real session never logged in MacroFactor: Garmin-only
            continue
        workouts.append(
            {
                "date": day,
                "workout_index": 0,
                "workout_name": "Full body",
                "duration_s": 2700.0,
                "exercises": len(EXERCISES),
                "sets": 3 * len(EXERCISES),
                "sets_standard": 3 * len(EXERCISES),
                "export_ts": export,
            }
        )
        index = 0
        for name, (_region, _cal, _share, weight, reps) in EXERCISES.items():
            for _ in range(3):
                sets.append(
                    {
                        "date": day,
                        "workout_index": 0,
                        "set_index": index,
                        "exercise": name,
                        "set_type": "standard",
                        "weight_kg": weight + (number % 4) * (2.5 if weight else 0),
                        "reps": reps,
                        "export_ts": export,
                    }
                )
                index += 1
        for muscle, count in zip(MUSCLES, (3.0, 1.5, 3.0, 3.0, 3.0, 1.5, 1.5, 3.0), strict=True):
            muscles.append({"date": day, "muscle": muscle, "sets": count, "export_ts": export})
    return (
        typed(workouts, WORKOUT_COLUMNS),
        typed(sets, SET_COLUMNS),
        typed(muscles, MUSCLE_SET_COLUMNS),
    )


def _nutrition(dates: pd.DatetimeIndex, rng, export: pd.Timestamp) -> pd.DataFrame:
    n = len(dates)
    kcal = 3100 + rng.normal(0, 400, n)
    logged = rng.random(n) > 0.1
    status = np.where(logged, "complete", "missing")
    kcal = np.where(logged, kcal, np.nan)
    if n > 20:
        status[10] = "fasting"
        status[20] = "partial"
        kcal[10] = 0.0
    df = pd.DataFrame(
        {
            "date": dates,
            "calories_kcal": kcal,
            "protein_g": np.where(logged, 165 + rng.normal(0, 20, n), np.nan),
            "carbs_g": np.where(logged, 340 + rng.normal(0, 50, n), np.nan),
            "fat_g": np.where(logged, 95 + rng.normal(0, 15, n), np.nan),
            "log_status": status,
            "macros_logged": np.where(logged, True, None),
            "macros_complete": np.where(logged, rng.random(n) > 0.4, None),
            "expenditure_kcal": 3150 + np.cumsum(rng.normal(0, 3, n)),
            "export_ts": export,
        }
    )
    if n > 20:
        df.loc[10, ["protein_g", "carbs_g", "fat_g"]] = 0.0
        df.loc[10, ["macros_logged", "macros_complete"]] = True
    df.loc[df.index[-1], "log_status"] = "complete"
    df.loc[df.index[-1], ["calories_kcal", "protein_g", "carbs_g", "fat_g"]] = [3000, 160, 330, 90]
    df.loc[df.index[-1], ["macros_logged", "macros_complete"]] = True
    # Alcohol on about 1 logged day in 7, more often on Fridays and Saturdays. A generator of its
    # own, so the rest of the made-up athlete stays as it was before M10.
    drinks = np.random.default_rng(n)
    weekend = pd.DatetimeIndex(dates).day_of_week.isin([4, 5])
    drank = drinks.random(n) < np.where(weekend, 0.3, 0.08)
    grams = np.where(drank, np.round(drinks.uniform(15, 60, n)), 0.0)
    df["alcohol_g"] = np.where(df["log_status"] == "missing", np.nan, grams)
    return df.reindex(columns=list(NUTRITION_COLUMNS)).astype(NUTRITION_COLUMNS)


def _weights(dates: pd.DatetimeIndex, rng) -> pd.DataFrame:
    picked = dates[rng.random(len(dates)) > 0.3]
    df = pd.DataFrame(
        {
            "date": picked,
            "weight_kg": 80
            + np.cumsum(rng.normal(0, 0.03, len(picked)))
            + rng.normal(0, 0.4, len(picked)),
            "source": "macrofactor",
        }
    )
    return df.reindex(columns=list(DAILY_BODY_WEIGHT_COLUMNS)).astype(DAILY_BODY_WEIGHT_COLUMNS)


def _entry(number: int, kind: str, day: pd.Timestamp, answers: dict) -> Entry:
    return Entry(
        f"entry-{number}",
        source="app",
        kind=kind,
        entry_date=day.date().isoformat(),
        submitted_at_utc=f"{day.date().isoformat()}T06:10:00.000Z",
        utc_offset_min=60,
        questions_version=1,
        answers=answers,
        deleted_at_utc=None,
        seq=number,
        raw_path=None,
    )


def _journal(today, entries_days, check_in_today, rng, strength_day=None):
    entries = []
    for back in range(entries_days, -1, -1):
        day = today - pd.Timedelta(days=back)
        if back == 0 and not check_in_today:
            continue
        answers = {
            "recovery": int(rng.integers(3, 9)),
            "sleep_quality": int(rng.integers(2, 5)),
            "fatigue": int(rng.integers(2, 5)),
            "soreness": int(rng.integers(1, 4)),
            "stress": int(rng.integers(2, 5)),
            "illness": "none",
            "injury_running": "none",
            "injury_strength": "none",
            "saw_garmin_first": "no",
        }
        if back == 3:
            answers["notes"] = "Slept in a hotel."
        entries.append(_entry(len(entries) + 1, "morning", day, answers))
    entries.append(
        _entry(
            len(entries) + 1,
            "session",
            strength_day if strength_day is not None else today - pd.Timedelta(days=1),
            {"sport": "strength", "session_rpe": 5, "performance": 3, "notes": "Felt fine."},
        )
    )
    entries.append(
        _entry(
            len(entries) + 1,
            "session",
            today - pd.Timedelta(days=2),
            {"sport": "other", "session_rpe": 3, "performance": 3},
        )
    )
    return build_morning(entries), build_sessions(entries)


def write_processed(
    settings: Settings,
    today: pd.Timestamp,
    *,
    days: int = 430,
    macrofactor: bool = True,
    journal: bool = True,
    periods: bool = True,
    exercises: bool = True,
    check_in_today: bool = True,
    data_ends_days_ago: int = 0,
    seed: int = 11,
    referee: bool = True,
    hrv: bool = True,
    food_ends_days_ago: int = 18,
) -> None:
    """Write made-up processed tables to `settings.processed_dir` (and, with `referee`, a
    made-up referee record in `settings.db_dir`)."""
    rng = np.random.default_rng(seed)
    today = pd.Timestamp(today).normalize()
    last = today - pd.Timedelta(days=data_ends_days_ago)
    dates = pd.date_range(end=last, periods=days, freq="D").astype("datetime64[us]")
    switch = today - pd.Timedelta(days=300)
    gap = (days - 40, days - 35) if days > 60 else None
    wellness = _wellness(dates, rng, gap)
    if not hrv:  # a watch without HRV
        wellness = wellness.assign(hrv_last_night_avg=np.nan, hrv_status=None)
        wellness = wellness.astype(WELLNESS_COLUMNS)
    if days > 200:  # three unobserved weeks: "no data" columns
        blank = (wellness["calendar_date"] >= today - pd.Timedelta(days=110)) & (
            wellness["calendar_date"] <= today - pd.Timedelta(days=96)
        )
        wellness.loc[blank, wellness.columns.drop("calendar_date")] = pd.NA
    observed_days = set(wellness.loc[wellness["rhr_bpm"].notna(), "calendar_date"])
    plan = [p for p in _sessions_plan(dates, rng) if p[0] in observed_days]
    plan = [p for p in plan if p[0] < today]  # today's session is added below, when it fits
    if data_ends_days_ago == 0 and days > 200:
        plan.append((today, "running", 30, 5.0, 40.0, 140))
    if days <= 200:
        plan = [(last, "running", 30, 5.0, 40.0, 140)]
    activities, fit_files, records = _activities(plan, rng, switch)

    last_export = today - pd.Timedelta(days=9)
    workouts = typed([], WORKOUT_COLUMNS)
    sets = typed([], SET_COLUMNS)
    muscles = typed([], MUSCLE_SET_COLUMNS)
    nutrition = typed([], NUTRITION_COLUMNS)
    weights = typed([], DAILY_BODY_WEIGHT_COLUMNS)
    if macrofactor:
        workouts, sets, muscles = _strength(plan, today, last_export)
        food_end = today - pd.Timedelta(days=food_ends_days_ago)
        food_dates = pd.date_range(end=food_end, periods=min(days, 360), freq="D")
        nutrition = _nutrition(food_dates.astype("datetime64[us]"), rng, last_export)
        weight_dates = pd.date_range(end=today - pd.Timedelta(days=4), periods=min(days, 360))
        weights = _weights(weight_dates.astype("datetime64[us]"), rng)

    morning, session_entries = _journal(today, 0, False, rng)
    morning, session_entries = morning.iloc[0:0], session_entries.iloc[0:0]
    if journal:
        strength_days = [p[0] for p in plan if p[1] == "strength_training"]
        latest = max(strength_days) if strength_days else None
        morning, session_entries = _journal(today, min(20, days - 1), check_in_today, rng, latest)

    period_rows = []
    if periods and days > 200:
        period_rows = [
            {
                "start": today - pd.Timedelta(days=70),
                "end": today - pd.Timedelta(days=50),
                "affects": "running",
                "level": "limits",
            }
        ]
    injury_columns = {
        "start": "datetime64[us]",
        "end": "datetime64[us]",
        "affects": "string",
        "level": "string",
    }
    exercise_table = None
    if exercises and macrofactor:
        exercise_table = typed(
            [
                {
                    "exercise": name,
                    "region": region,
                    "calisthenics": calisthenics,
                    "body_weight_share": share,
                    "reviewed": True,
                    "basis": "muscles",
                }
                for name, (region, calisthenics, share, _w, _r) in EXERCISES.items()
            ],
            dict(zip(EXERCISE_FILE_COLUMNS, EXERCISE_COLUMNS.values(), strict=True)),
        )
    fetched = pd.Series(
        (dates + pd.Timedelta(days=1)).to_numpy(), index=dates, dtype="datetime64[us]"
    )
    if data_ends_days_ago == 0:  # fetched this morning: today's whole-day values are partial
        fetched.loc[today] = today + pd.Timedelta(hours=6)
    inputs = FeatureInputs(
        wellness,
        activities,
        fit_files,
        records,
        workouts,
        sets,
        morning,
        session_entries,
        typed(period_rows, injury_columns),
        [],
        fetched,
        exercise_table,
        weights,
    )
    features = build_features(inputs, LoadConfig(), RecoveryConfig())
    out = settings.processed_dir
    write_parquet(wellness, out / "daily_wellness.parquet")
    write_parquet(activities, out / "activities.parquet")
    for attribute, filename in FEATURE_TABLE_FILES.items():
        write_parquet(getattr(features, attribute), out / filename)
    if macrofactor:
        write_parquet(workouts, out / "mf_workouts.parquet")
        write_parquet(sets, out / "mf_sets.parquet")
        write_parquet(muscles, out / "mf_muscle_sets.parquet")
        write_parquet(nutrition, out / "daily_nutrition.parquet")
        write_parquet(weights, out / "daily_body_weight.parquet")
        # One food-log export so far: nothing to compare it with (D70).
        export = typed(
            [{"export_ts": last_export + pd.Timedelta(hours=20)}], EXPORT_CHANGES_COLUMNS
        )
        write_parquet(export, out / "nutrition_export_changes.parquet")
    # M10's feature tables, as `coach rebuild` writes them (empty without MacroFactor).
    write_parquet(build_nutrition_features(nutrition), out / "nutrition_features.parquet")
    write_parquet(build_weight_features(weights), out / "weight_features.parquet")
    if journal:
        write_parquet(morning, out / "journal_morning.parquet")
        write_parquet(session_entries, out / "journal_sessions.parquet")
    write_parquet(
        validation_report(wellness, activities, fit_files, records, features.issues),
        out / "validation_report.parquet",
    )
    write_parquet(build_coverage(wellness, activities, fit_files), out / "coverage.parquet")
    if referee:
        _referee(settings, today, activities)


def _referee(settings: Settings, today: pd.Timestamp, activities: pd.DataFrame) -> None:
    """The referee's record (M9): a card for each of the last 7 days and tomorrow, made the
    evening before; each day with a check-in shown with it the next morning. One run done
    with the generic easy workout, so a swap shows."""
    from coach.analysis import views
    from coach.recommend.referee import make_card, show_in_cli
    from coach.recommend.settings import RefereeSettings
    from coach.recommend.store import RefereeStore, referee_table

    out = settings.processed_dir
    runs = activities[activities["activity_type"] == "running"]
    workouts = [] if runs.empty else [
        {
            "activity_id": int(runs["activity_id"].iloc[-1]),
            "workout_index": 0,
            "workout_name": "Easy (HR cap)",
            "sport": "RUNNING",
            "workout_phrase": None,
        }
    ]  # fmt: skip
    write_parquet(
        typed(workouts, garmin.ACTIVITY_WORKOUT_COLUMNS), out / "activity_workouts.parquet"
    )
    tables = views.load_tables(out)
    zone = timezone(timedelta(hours=1))
    with RefereeStore(settings.referee_db_path) as store:
        for back in range(6, -2, -1):
            day = (today - pd.Timedelta(days=back)).date()
            evening = datetime.combine(day - timedelta(days=1), time(20), zone)
            card, _new = make_card(store, tables, day, evening, RefereeSettings())
            if back >= 0:
                show_in_cli(store, card, tables, datetime.combine(day, time(7, 30), zone))
        write_parquet(referee_table(store), out / "referee.parquet")


def write_config(folder: Path) -> Path:
    """A config file pointing at a made-up data folder, for `COACH_CONFIG`."""
    data, local = folder / "TrainingData", folder / "local"
    path = folder / "config.toml"
    path.write_text(
        f"data_dir = '{data}'\ndb_dir = '{local}'\n",
        encoding="utf-8",
    )
    return path
