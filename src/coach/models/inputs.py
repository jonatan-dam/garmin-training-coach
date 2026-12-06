"""M11's model inputs, version 1 (D72-D74): one row per target date, every input as it was known
at that target's prediction time.

The rules are fixed in `docs/preregistration/m11.md` (sections 2-4), written and committed before
any model ran on real data. They are constants here, not settings in config.toml: a change is a
new version of the note, with a date and a reason, and results name the version they used.

- T1, the primary target: the morning recovery rating on P, predicted on the morning of P before
  the check-in. The watch's night of P is known; the check-in of P is not.
- T2, the secondary target: M7's HRV score for the night of P (+ = worse), predicted on the
  evening of P-1. Nothing from the night of P. A measurement, not the truth about recovery.

Food comes only through `nutrition_row_for_morning` (the row for P-2, D68) and weight only through
`weight_row_for_morning` (the row for P-1), both called with P. Missing stays missing (NaN): the
model's fill step decides what a gap counts as, from its training rows only.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from coach.features.nutrition import (
    M11_NUTRITION_SET,
    NUTRITION_FEATURE_COLUMNS,
    nutrition_row_for_morning,
)
from coach.features.nutrition import READ_DAYS_BACK as FOOD_DAYS_BACK
from coach.features.weight import WEIGHT_FEATURE_COLUMNS, weight_row_for_morning

# Version 2 (2026-11-07, with M12, D84): finished stretches are stored in the evaluation record
# and shown as stored; nothing else changes (the note's "Versions").
MODEL_NOTE_VERSION = 2

# Section 7: T2 history ends with the week of Monday 2 Nov 2026; T2 forward starts on Monday
# 9 Nov 2026, the Monday after the note was committed (765f3ed, 2026-11-07).
T2_HISTORY_LAST = pd.Timestamp("2026-11-02")
T2_FORWARD_FROM = pd.Timestamp("2026-11-09")

# Section 2: the tables M11 reads. `daily_nutrition` is read only to tell "no food log" from
# "tables built before M10" (section 10); no value from it enters a model.
MODEL_TABLE_FILES = {
    "journal_morning": "journal_morning.parquet",
    "recovery_baseline": "recovery_baseline.parquet",
    "daily_load": "daily_load.parquet",
    "daily_flags": "daily_flags.parquet",
    "nutrition_features": "nutrition_features.parquet",
    "weight_features": "weight_features.parquet",
    "daily_nutrition": "daily_nutrition.parquet",
}

HRV, SLEEP, RHR, STRESS = "hrv_last_night_avg", "sleep_s", "rhr_bpm", "stress_avg"
STRENGTH_DAYS, STRENGTH_MIN_COVERED = 7, 6  # input 9: 6 of 7 days observed (D34)

# Section 4, in its order. Inputs 1-12 are in both targets' model without food.
BASE_INPUTS = (
    "hrv_score",
    "hrv_trend_score",
    "sleep_score",
    "rhr_score",
    "stress_score",
    "trimp_1d",
    "trimp_7d",
    "trimp_28d",
    "strength_sessions_7d",
    "weekend",
    "weight_7d",
    "weight_change_28d",
)
CHECK_IN_INPUTS = ("rating_prev", "illness_prev")  # 13-14: T1 only (D74)
FOOD_INPUTS = tuple(M11_NUTRITION_SET)  # 15-18: the model with food only (M10's note, section 5)
FOOD_TRENDS = ("kcal_28d", "kcal_7d_vs_28d", "protein_28d")  # comparison 4 needs all three
ALL_INPUTS = BASE_INPUTS + CHECK_IN_INPUTS + FOOD_INPUTS
assert FOOD_INPUTS == (*FOOD_TRENDS, "days_logged_7")  # the note's order

# The latest date each input may read, in days before P (the leak tests use these).
CUT_OFF_DAYS = {
    "hrv_score": None,  # the night: 0 for T1, 1 for T2 (Target.night_back)
    "hrv_trend_score": None,
    "sleep_score": None,
    "rhr_score": 1,
    "stress_score": 1,
    "trimp_1d": 1,
    "trimp_7d": 1,
    "trimp_28d": 1,
    "strength_sessions_7d": 1,
    "weekend": 0,  # the calendar only
    "weight_7d": 1,
    "weight_change_28d": 1,
    "rating_prev": 1,
    "illness_prev": 1,
    **dict.fromkeys(FOOD_INPUTS, FOOD_DAYS_BACK),
}


@dataclass(frozen=True)
class Target:
    key: str  # the `--target` value
    code: str
    title: str
    inputs: tuple[str, ...]  # the model without food, in section 4's order
    night_back: int  # the night whose HRV and sleep scores are known: P (0) or P-1 (1)
    clip: tuple[float, float] | None  # predictions held within this range
    unit: str
    rows_name: str  # what a target row is called in the report

    @property
    def food_model_inputs(self) -> tuple[str, ...]:
        return self.inputs + FOOD_INPUTS

    def cut_off(self, name: str) -> int:
        days = CUT_OFF_DAYS[name]
        return self.night_back if days is None else days


RATING = Target(
    "rating",
    "T1",
    "Morning recovery rating, 0-10, predicted on the morning before the check-in",
    BASE_INPUTS + CHECK_IN_INPUTS,
    0,
    (0.0, 10.0),
    "rating points",
    "check-ins",
)
HRV_SCORE = Target(
    "hrv",
    "T2",
    "HRV score (+ = worse than usual), predicted the evening before",
    BASE_INPUTS,
    1,
    None,
    "score units",
    "scored nights",
)
TARGETS = {"rating": RATING, "hrv": HRV_SCORE}

ROW_COLUMNS = ("date", "target", *ALL_INPUTS, "food_covered", "food_full")


# --- reading the tables ---------------------------------------------------------------------------


def _get(tables, name: str) -> pd.DataFrame | None:
    """A table from `views.Tables` (or anything with `get`), None when missing or empty."""
    return tables.get(name)


def _days(values) -> pd.DatetimeIndex:
    return pd.DatetimeIndex(pd.to_datetime(values)).normalize().astype("datetime64[ns]")


def _float(column: pd.Series) -> np.ndarray:
    return column.to_numpy(dtype="float64", na_value=np.nan)


def _by_date(table: pd.DataFrame | None, date_column: str, column: str) -> pd.Series:
    """`column` by date as floats (NaN for any null), the latest row of a date winning."""
    if table is None or column not in table:
        return pd.Series(dtype="float64", index=pd.DatetimeIndex([], dtype="datetime64[ns]"))
    days = _days(table[date_column])
    series = pd.Series(_float(table[column]), index=days)
    return series[~series.index.duplicated(keep="last")].sort_index()


def _metric(baseline: pd.DataFrame | None, metric: str, column: str) -> pd.Series:
    """`recovery_baseline.<column>` of one metric by date (section 2: null without a row)."""
    if baseline is None:
        return _by_date(None, "date", column)
    return _by_date(baseline[baseline["metric"] == metric], "date", column)


def rating_targets(tables) -> pd.Series:
    """T1's rows: every check-in date with a rating, by date (section 3)."""
    ratings = _by_date(_get(tables, "journal_morning"), "entry_date", "recovery")
    return ratings[ratings.notna()]


def hrv_targets(tables) -> pd.Series:
    """T2's rows: every date with an HRV score, by date (section 3)."""
    scores = _metric(_get(tables, "recovery_baseline"), HRV, "score")
    return scores[scores.notna()]


def targets(target: Target, tables) -> pd.Series:
    return rating_targets(tables) if target.key == RATING.key else hrv_targets(tables)


def _illness(flags: pd.DataFrame | None) -> pd.Series:
    """Input 14: 1 when the illness answer is not `none`, 0 when it is, NaN when unknown."""
    if flags is None or "illness" not in flags:
        return _by_date(None, "date", "illness")
    answer = flags["illness"].astype("object")
    known = answer.notna().to_numpy()
    none = answer.where(answer.notna(), "").astype(str).eq("none").to_numpy()
    coded = np.where(known, np.where(none, 0.0, 1.0), np.nan)
    return _by_date(pd.DataFrame({"date": flags["date"], "illness": coded}), "date", "illness")


def _strength_sessions_7d(load: pd.DataFrame | None) -> pd.Series:
    """Input 9 on each date D: strength sessions over D-6 .. D, nulls skipped, null unless at
    least 6 of the 7 days are observed (`days_covered_7` on D)."""
    sessions = _by_date(load, "date", "strength_sessions")
    if sessions.empty:
        return sessions
    covered = _by_date(load, "date", "days_covered_7")
    span = pd.date_range(sessions.index.min(), sessions.index.max(), freq="D")
    total = sessions.reindex(span).rolling(STRENGTH_DAYS, min_periods=1).sum()
    return total.where(covered.reindex(span) >= STRENGTH_MIN_COVERED)


def _empty(columns: dict[str, str]) -> pd.DataFrame:
    return pd.DataFrame(columns=list(columns)).astype(columns)


def _morning_rows(helper, features: pd.DataFrame | None, columns, dates) -> pd.DataFrame:
    """One helper row per morning P, in the order of `dates`."""
    table = _empty(columns) if features is None else features
    if len(dates) == 0:
        return _empty(columns)
    return pd.concat([helper(table, day) for day in dates], ignore_index=True)


def input_frame(target: Target, tables, dates) -> pd.DataFrame:
    """Every input of section 4 for each date P in `dates`, as known at `target`'s prediction
    time, plus `food_covered` (P-2 has a row in `nutrition_features`) and `food_full` (covered
    with all three food trends). Inputs the target does not use are present but never read."""
    days = _days(dates)
    previous = days - pd.Timedelta(days=1)
    night = days - pd.Timedelta(days=target.night_back)
    baseline = _get(tables, "recovery_baseline")
    load = _get(tables, "daily_load")

    out = pd.DataFrame({"date": days})
    out["hrv_score"] = _metric(baseline, HRV, "score").reindex(night).to_numpy()
    out["hrv_trend_score"] = _metric(baseline, HRV, "trend_score").reindex(night).to_numpy()
    out["sleep_score"] = _metric(baseline, SLEEP, "score").reindex(night).to_numpy()
    out["rhr_score"] = _metric(baseline, RHR, "score").reindex(previous).to_numpy()
    out["stress_score"] = _metric(baseline, STRESS, "score").reindex(previous).to_numpy()
    for name, column in (
        ("trimp_1d", "total_trimp"),
        ("trimp_7d", "total_trimp_7d"),
        ("trimp_28d", "total_trimp_28d"),
    ):
        out[name] = _by_date(load, "date", column).reindex(previous).to_numpy()
    out["strength_sessions_7d"] = _strength_sessions_7d(load).reindex(previous).to_numpy()
    out["weekend"] = (days.day_of_week >= 5).astype("float64")

    weight = _morning_rows(
        weight_row_for_morning, _get(tables, "weight_features"), WEIGHT_FEATURE_COLUMNS, days
    )
    for name in ("weight_7d", "weight_change_28d"):
        out[name] = _float(weight[name])

    journal = _get(tables, "journal_morning")
    out["rating_prev"] = _by_date(journal, "entry_date", "recovery").reindex(previous).to_numpy()
    out["illness_prev"] = _illness(_get(tables, "daily_flags")).reindex(previous).to_numpy()

    features = _get(tables, "nutrition_features")
    food = _morning_rows(nutrition_row_for_morning, features, NUTRITION_FEATURE_COLUMNS, days)
    for name in FOOD_INPUTS:
        out[name] = _float(food[name])
    covered_days = _days(features["date"]) if features is not None else _days([])
    covered = (days - pd.Timedelta(days=FOOD_DAYS_BACK)).isin(covered_days)
    out["food_covered"] = covered
    out["food_full"] = covered & out[list(FOOD_TRENDS)].notna().all(axis=1).to_numpy()
    for name in ALL_INPUTS:
        out[name] = out[name].astype("float64")
    return out


def target_rows(target: Target, tables) -> pd.DataFrame:
    """One row per target date (section 3), in date order: the date, the target and every
    input as known at the prediction time (section 4)."""
    found = targets(target, tables)
    rows = input_frame(target, tables, found.index)
    rows.insert(1, "target", found.to_numpy())
    return rows[list(ROW_COLUMNS)].reset_index(drop=True)
