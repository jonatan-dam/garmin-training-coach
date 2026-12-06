"""Validation report for the processed Garmin, FIT, MacroFactor and body-weight tables.

Checks flag rows for review; they never modify or drop data.
"""

from __future__ import annotations

from collections.abc import Iterable

import pandas as pd

REPORT_COLUMNS = ["table", "check", "key", "column", "value", "detail"]

# Plausible ranges (inclusive); None = unbounded on that side.
WELLNESS_RANGES: dict[str, tuple[float | None, float | None]] = {
    "rhr_bpm": (25, 120),
    "hr_max_bpm": (None, 230),
    "sleep_s": (1, 16 * 3600),
    "hrv_last_night_avg": (1, None),
    "steps": (0, None),
}
ACTIVITY_RANGES: dict[str, tuple[float | None, float | None]] = {
    "avg_hr_bpm": (None, 230),
    "max_hr_bpm": (None, 230),
    "distance_m": (0, None),
    "duration_s": (0, None),
    "elevation_gain_m": (0, None),
}
ACTIVITY_REQUIRED = ["activity_type", "start_utc", "duration_s"]
DUPLICATE_START_TOLERANCE = pd.Timedelta(seconds=60)
RECORD_RANGES: dict[str, tuple[float | None, float | None]] = {
    "heart_rate_bpm": (None, 230),
    "distance_m": (0, None),
    "speed_m_s": (None, 40),  # 144 km/h: a GPS spike for any sport here
}
# Records may start slightly before or end after the activity's summary times.
RECORD_WINDOW_SLACK = pd.Timedelta(seconds=60)


def _issue(table, check, key, column, value, detail) -> dict:
    return {
        "table": table,
        "check": check,
        "key": str(key),
        "column": column,
        "value": "" if value is None else str(value),
        "detail": detail,
    }


def _range_issues(df: pd.DataFrame, table: str, key: str, ranges: dict) -> list[dict]:
    issues = []
    for column, (low, high) in ranges.items():
        if column not in df:
            continue
        values = df[column]
        too_low = values < low if low is not None else pd.Series(False, index=df.index)
        too_high = values > high if high is not None else pd.Series(False, index=df.index)
        bad = (too_low.fillna(False) | too_high.fillna(False)).astype(bool)
        for _, row in df[bad].iterrows():
            issues.append(
                _issue(
                    table, "implausible", row[key], column, row[column], f"outside {low}..{high}"
                )
            )
    return issues


def _date_key(value) -> str:
    return value.date().isoformat() if pd.notna(value) else ""


def validate_daily_wellness(df: pd.DataFrame) -> list[dict]:
    issues = []
    total = len(df)
    for column in df.columns.drop("calendar_date"):
        missing = int(df[column].isna().sum())
        if missing:
            issues.append(
                _issue(
                    "daily_wellness", "missing", "", column, missing, f"{missing} of {total} days"
                )
            )
    keyed = df.assign(calendar_date=df["calendar_date"].map(_date_key))
    issues += _range_issues(keyed, "daily_wellness", "calendar_date", WELLNESS_RANGES)
    return issues


def validate_activities(df: pd.DataFrame) -> list[dict]:
    issues = []
    for column in ACTIVITY_REQUIRED:
        for _, row in df[df[column].isna()].iterrows():
            issues.append(
                _issue("activities", "missing_field", row["activity_id"], column, None, "")
            )
    issues += _range_issues(df, "activities", "activity_id", ACTIVITY_RANGES)
    for raw, converted in (
        ("self_eval_rpe_raw", "watch_rpe"),
        ("self_eval_feel_raw", "watch_feel"),
    ):
        if raw not in df:
            continue
        for _, row in df[df[raw].notna() & df[converted].isna()].iterrows():
            issues.append(
                _issue(
                    "activities",
                    "unexpected_code",
                    row["activity_id"],
                    raw,
                    row[raw],
                    "not on the verified scale; left unconverted",
                )
            )

    timed = df.dropna(subset=["start_utc"]).sort_values(["start_utc", "activity_id"])
    end = timed["end_utc"].fillna(timed["start_utc"] + pd.to_timedelta(timed["duration_s"], "s"))
    previous: pd.Series | None = None
    previous_end = None
    for index, row in timed.iterrows():
        if previous is not None:
            same_type = row["activity_type"] == previous["activity_type"]
            close_start = row["start_utc"] - previous["start_utc"] <= DUPLICATE_START_TOLERANCE
            if same_type and close_start:
                issues.append(
                    _issue(
                        "activities",
                        "duplicate",
                        row["activity_id"],
                        "start_utc",
                        row["start_utc"],
                        f"same type and start as activity {previous['activity_id']}",
                    )
                )
            elif pd.notna(previous_end) and row["start_utc"] < previous_end:
                issues.append(
                    _issue(
                        "activities",
                        "overlap",
                        row["activity_id"],
                        "start_utc",
                        row["start_utc"],
                        f"starts before activity {previous['activity_id']} ends",
                    )
                )
        previous, previous_end = row, end.loc[index]
    return issues


def validate_fit(
    activities: pd.DataFrame, fit_files: pd.DataFrame, records: pd.DataFrame
) -> list[dict]:
    """FIT coverage and per-second record checks, one issue per activity and check."""
    issues = []
    has_file = set(fit_files["activity_id"].dropna())
    # Only activities whose files were fetched (details come in the same pass), not manual ones.
    fetched = activities["has_details"].fillna(False).astype(bool)
    manual = activities["manual_activity"].fillna(False).astype(bool)
    for _, row in activities[fetched & ~manual].iterrows():
        if row["activity_id"] not in has_file:
            issues.append(_issue("activities", "no_fit_file", row["activity_id"], "", None, ""))
    for _, row in fit_files[fit_files["activity_id"].isna()].iterrows():
        issues.append(
            _issue(
                "fit_files",
                "fit_without_activity",
                row["fit_sha256"],
                "start_utc",
                row["start_utc"],
                "no activity starts within 60 s",
            )
        )
    for _, row in fit_files[fit_files["decode_errors"].fillna(0) > 0].iterrows():
        issues.append(
            _issue(
                "fit_files",
                "decode_error",
                row["fit_sha256"],
                "",
                row["decode_errors"],
                "file may be truncated or corrupt",
            )
        )

    linked = records.dropna(subset=["activity_id"])
    window = activities.set_index("activity_id")[["start_utc", "end_utc", "duration_s"]]
    window = window.assign(
        end_utc=window["end_utc"].fillna(
            window["start_utc"] + pd.to_timedelta(window["duration_s"], "s")
        )
    )
    joined = linked.join(window, on="activity_id")
    outside = (joined["time_utc"] < joined["start_utc"] - RECORD_WINDOW_SLACK) | (
        joined["time_utc"] > joined["end_utc"] + RECORD_WINDOW_SLACK
    )
    for activity_id, count in joined[outside.fillna(False)].groupby("activity_id").size().items():
        issues.append(
            _issue(
                "activity_records",
                "outside_activity_window",
                activity_id,
                "time_utc",
                count,
                f"{count} records outside the activity's start..end",
            )
        )
    for column, (low, high) in RECORD_RANGES.items():
        values = records[column]
        bad = pd.Series(False, index=records.index)
        if low is not None:
            bad |= (values < low).fillna(False).astype(bool)
        if high is not None:
            bad |= (values > high).fillna(False).astype(bool)
        flagged = records[bad]
        key = flagged["activity_id"].astype("string").fillna(flagged["fit_sha256"])
        for activity_key, group in flagged.groupby(key):
            issues.append(
                _issue(
                    "activity_records",
                    "implausible",
                    activity_key,
                    column,
                    len(group),
                    f"{len(group)} records outside {low}..{high}",
                )
            )
    return issues


def validation_report(
    daily: pd.DataFrame,
    activities: pd.DataFrame,
    fit_files: pd.DataFrame | None = None,
    records: pd.DataFrame | None = None,
    extra: Iterable[dict] = (),
) -> pd.DataFrame:
    """All issues; `extra` holds issues already found elsewhere (e.g. while parsing)."""
    issues = validate_daily_wellness(daily) + validate_activities(activities)
    if fit_files is not None and records is not None:
        issues += validate_fit(activities, fit_files, records)
    issues += list(extra)
    return pd.DataFrame(issues, columns=REPORT_COLUMNS).astype("string")


# MacroFactor and body weight (M5).
NUTRITION_KCAL_RANGE = (500, 8000)  # on `complete` days
EXPENDITURE_KCAL_RANGE = (1000, 7000)  # MacroFactor's estimated TDEE (D51)
ALCOHOL_G_MAX = 200  # M10 note, section 2
SET_RANGES: dict[str, tuple[float | None, float | None]] = {
    "weight_kg": (0, 400),
    "reps": (0, 100),
    "rir": (0, 10),
}
SHORT_WORKOUT_S = 10 * 60
WEIGHT_RANGE: dict[str, tuple[float | None, float | None]] = {"weight_kg": (30, 200)}
WEIGHT_JUMP_KG = 3.0  # between weigh-ins of one source at most WEIGHT_JUMP_DAYS apart
WEIGHT_JUMP_DAYS = 2
SOURCE_DISAGREEMENT_KG = 1.0


def _after_export(df: pd.DataFrame, table: str) -> list[dict]:
    late = df[df["date"] > df["export_ts"].dt.normalize()]
    return [
        _issue(table, "after_export", _date_key(row.date), "date", None, "dated after the export")
        for row in late.itertuples()
    ]


def validate_nutrition(daily: pd.DataFrame) -> list[dict]:
    issues = _after_export(daily, "daily_nutrition")
    low, high = NUTRITION_KCAL_RANGE
    complete = daily[daily["log_status"] == "complete"]
    kcal = complete["calories_kcal"]
    for row in complete[(kcal < low) | (kcal > high)].itertuples():
        issues.append(
            _issue(
                "daily_nutrition",
                "implausible",
                _date_key(row.date),
                "calories_kcal",
                row.calories_kcal,
                f"outside {low}..{high} on a complete day",
            )
        )
    if "expenditure_kcal" in daily:
        issues += _range_issues(
            daily.assign(key=daily["date"].map(_date_key)),
            "daily_nutrition",
            "key",
            {"expenditure_kcal": EXPENDITURE_KCAL_RANGE},
        )
    if "alcohol_g" in daily:
        heavy = (daily["alcohol_g"] > ALCOHOL_G_MAX).fillna(False).astype(bool)
        for row in daily[heavy].itertuples():
            issues.append(
                _issue(
                    "daily_nutrition",
                    "implausible",
                    _date_key(row.date),
                    "alcohol_g",
                    row.alcohol_g,
                    f"above {ALCOHOL_G_MAX} g on a day",
                )
            )
    # Macros implying clearly more energy than logged (the reverse of quick-added calories).
    over = daily["kcal_unexplained"] < -0.10 * daily["calories_kcal"]
    for row in daily[over.fillna(False).astype(bool)].itertuples():
        issues.append(
            _issue(
                "daily_nutrition",
                "macros_exceed_kcal",
                _date_key(row.date),
                "kcal_unexplained",
                row.kcal_unexplained,
                "macros imply > 10 % more kcal than logged",
            )
        )
    return issues


def validate_mf_workouts(workouts: pd.DataFrame, sets: pd.DataFrame) -> list[dict]:
    issues = _after_export(workouts, "mf_workouts")
    for row in workouts[workouts["duration_s"] < SHORT_WORKOUT_S].itertuples():
        issues.append(
            _issue(
                "mf_workouts",
                "short_workout",
                _date_key(row.date),
                "duration_s",
                row.duration_s,
                "under 10 min",
            )
        )
    for day, count in workouts.groupby("date").size().items():
        if count > 1:
            issues.append(
                _issue(
                    "mf_workouts",
                    "several_workouts",
                    _date_key(day),
                    "",
                    count,
                    "matching to Garmin by date is ambiguous (D32)",
                )
            )
    keyed = sets.assign(
        key=sets["date"].map(_date_key).astype("string")
        + "/"
        + sets["workout_index"].astype("string")
        + "/"
        + sets["set_index"].astype("string")
    )
    issues += _range_issues(keyed, "mf_sets", "key", SET_RANGES)
    return issues


def validate_body_weight(body_weight: pd.DataFrame) -> list[dict]:
    keyed = body_weight.assign(
        key=body_weight["date"].map(_date_key).astype("string") + "/" + body_weight["source"]
    )
    issues = _range_issues(keyed, "body_weight", "key", WEIGHT_RANGE)
    for source, group in keyed.groupby("source"):
        group = group.sort_values(["date", "measured_utc"])
        jump = group["weight_kg"].diff().abs()
        days = group["date"].diff().dt.days
        for row in group[(jump > WEIGHT_JUMP_KG) & (days <= WEIGHT_JUMP_DAYS)].itertuples():
            issues.append(
                _issue(
                    "body_weight",
                    "weight_jump",
                    row.key,
                    "weight_kg",
                    row.weight_kg,
                    f"> {WEIGHT_JUMP_KG} kg from the previous {source} weigh-in "
                    f"within {WEIGHT_JUMP_DAYS} days",
                )
            )
    macrofactor = keyed[keyed["source"] == "macrofactor"].set_index("date")["weight_kg"]
    garmin_first = keyed[keyed["source"] == "garmin"].groupby("date")["weight_kg"].first()
    both = pd.concat([macrofactor, garmin_first], axis=1, keys=["mf", "garmin"]).dropna()
    for day, row in both[(both["mf"] - both["garmin"]).abs() > SOURCE_DISAGREEMENT_KG].iterrows():
        issues.append(
            _issue(
                "body_weight",
                "sources_disagree",
                _date_key(day),
                "weight_kg",
                row["mf"],
                f"Garmin {row['garmin']:.1f} kg the same day",
            )
        )
    return issues
