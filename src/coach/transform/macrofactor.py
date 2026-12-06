"""Build nutrition, scale-weight and strength tables from the latest MacroFactor exports.

The latest export (by the export time in its file name) is used for each table (D30); older
exports stay in the raw store for as-of reconstruction. Missing data stays missing: a blank
cell is null, an unlogged day has null intake, never 0 (D15). Problems found while parsing
(duplicate dates, unreadable cells) are returned as validation issues; values are not changed.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from datetime import datetime

import numpy as np
import pandas as pd

from coach.features.nutrition import USABLE_STATUSES
from coach.ingest.macrofactor import (
    EXERCISE_SHEETS,
    FOOD_LOG,
    FOOD_LOG_SHEETS,
    SOURCE,
    WORKOUTS,
)
from coach.storage.catalog import Catalog
from coach.storage.raw_store import RawStore
from coach.validate.checks import _issue

NUTRITION_COLUMNS = {
    "date": "datetime64[us]",
    "calories_kcal": "float64",
    "protein_g": "float64",
    "carbs_g": "float64",
    "fat_g": "float64",
    # Micronutrients `Alcohol (g)` (M10, D66): a blank cell on a logged day is 0, none logged;
    # null on a missing day, and everywhere when the export has no such column.
    "alcohol_g": "float64",
    "log_status": "string",  # complete / partial / fasting / missing (D15)
    "macros_logged": "boolean",
    "kcal_unexplained": "float64",
    "macros_complete": "boolean",
    "fasting": "boolean",
    "expenditure_kcal": "float64",  # MacroFactor's estimated TDEE; display only (D51)
    "export_ts": "datetime64[us]",
}
MUSCLE_SET_COLUMNS = {
    "date": "datetime64[us]",
    "muscle": "string",
    "sets": "float64",  # a primary muscle counts 1 per set, a secondary 0.5 (MacroFactor's own)
    "export_ts": "datetime64[us]",
}
SCALE_WEIGHT_COLUMNS = {
    "date": "datetime64[us]",
    "weight_kg": "float64",
    "body_fat_pct": "float64",
    "export_ts": "datetime64[us]",
}
SET_COLUMNS = {
    "date": "datetime64[us]",
    "workout_index": "Int64",  # workouts on the same date, in file order (so far at most one)
    "set_index": "Int64",  # row order within the workout; no set numbers in the export
    "exercise": "string",  # the name without its superset or circuit tag
    "group_tag": "string",  # SS1, C1, ...: the tag MacroFactor writes in the name (`… ∈ SS1`)
    "set_type": "string",
    "side": "string",  # L / R for one-side sets, else null
    "weight_kg": "float64",  # total load, base weight included
    "reps": "float64",
    "rir": "float64",
    "duration_s": "float64",
    "distance_m": "float64",
    "base_weight_kg": "float64",  # bar or machine weight, informational only
    "export_ts": "datetime64[us]",
}
SET_TYPES = {
    "Standard Set": "standard",
    "Warm-Up Set": "warm_up",
    "Failure Set": "failure",
    "Mini-set": "mini",
    "Myo Set": "myo",
}
WORKOUT_COLUMNS = {
    "date": "datetime64[us]",
    "workout_index": "Int64",
    "workout_name": "string",
    "duration_s": "float64",
    "exercises": "Int64",
    "sets": "Int64",
    **{f"sets_{name}": "Int64" for name in SET_TYPES.values()},
    "export_ts": "datetime64[us]",
}

# MacroFactor's macros miss quick-added calories; above this share of kcal the macros are
# only a lower bound (roadmap M5: the gap distribution dips at 8-10 %).
MACROS_COMPLETE_MAX_GAP = 0.10
ALCOHOL_COLUMN = "Alcohol (g)"
_SIDE = re.compile(r"\s*\((L|R)\)$")
_GROUP_TAG = re.compile(r"\s*∈\s*(\S+)\s*$")
_MUSCLE_SETS_SUFFIX = " (sets)"


@dataclass(frozen=True)
class Export:
    data: bytes
    export_ts: datetime
    filename: str


def latest_export(store: RawStore, catalog: Catalog, kind: str) -> Export | None:
    """The export with the newest export time; on a tie, the one imported last."""
    best = None
    for fetch in catalog.fetches(SOURCE, kind):
        if not fetch.raw_path:
            continue
        exported = datetime.fromisoformat(fetch.params["export_ts"])
        if best is None or exported >= best[0]:
            best = (exported, fetch)
    if best is None:
        return None
    exported, fetch = best
    return Export(store.read(fetch.raw_path), exported, fetch.params["filename"])


def _empty(columns: dict[str, str]) -> pd.DataFrame:
    return pd.DataFrame(columns=list(columns)).astype(columns)


def _finish(df: pd.DataFrame, columns: dict[str, str], sort: list[str]) -> pd.DataFrame:
    df = df[list(columns)].astype(columns)
    return df.sort_values(sort, kind="stable").reset_index(drop=True)


def _parse_date(value) -> pd.Timestamp:
    """Real dates, `dd/mm/yyyy` text (Fasting, Partial Logging) or ISO text; else NaT."""
    if isinstance(value, datetime):
        return pd.Timestamp(value).normalize()
    if isinstance(value, str):
        for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
            try:
                return pd.Timestamp(datetime.strptime(value.strip(), fmt))
            except ValueError:
                pass
    return pd.NaT


def _read_sheets(data: bytes) -> dict[str, pd.DataFrame]:
    """Allowlisted sheets present in the workbook, as read (other sheets are never read)."""
    with pd.ExcelFile(io.BytesIO(data), engine="openpyxl") as workbook:
        present = [sheet for sheet in FOOD_LOG_SHEETS if sheet in workbook.sheet_names]
        return {sheet: pd.read_excel(workbook, sheet_name=sheet, dtype=object) for sheet in present}


def read_exercise_sheets(data: bytes) -> dict[str, pd.DataFrame]:
    """The sheets `coach exercises` classifies lifts from, as read; absent sheets are left out."""
    with pd.ExcelFile(io.BytesIO(data), engine="openpyxl") as workbook:
        present = [sheet for sheet in EXERCISE_SHEETS if sheet in workbook.sheet_names]
        return {sheet: pd.read_excel(workbook, sheet_name=sheet, dtype=object) for sheet in present}


def _dated(sheet: pd.DataFrame | None, name: str, issues: list[dict]) -> pd.DataFrame:
    """A sheet indexed by parsed date; unreadable dates dropped and duplicates kept last."""
    if sheet is None or "Date" not in sheet:
        return pd.DataFrame(index=pd.DatetimeIndex([], name="date"))
    dates = sheet["Date"].map(_parse_date)
    for value in sheet.loc[dates.isna(), "Date"]:
        issues.append(_issue("macrofactor", "unreadable_date", "", name, value, "row skipped"))
    df = sheet[dates.notna()].set_index(pd.DatetimeIndex(dates[dates.notna()], name="date"))
    duplicated = df.index.duplicated(keep="last")
    for day in df.index[duplicated].unique():
        issues.append(
            _issue("macrofactor", "duplicate_date", day.date(), name, None, "last row used")
        )
    return df[~duplicated]


def _numbers(df: pd.DataFrame, column: str) -> pd.Series:
    if column not in df:
        return pd.Series(float("nan"), index=df.index)
    return pd.to_numeric(df[column], errors="coerce").astype("float64")


def _flag(df: pd.DataFrame, column: str, name: str, issues: list[dict]) -> pd.Series:
    """Yes/No text → boolean; anything else is null (and reported unless blank)."""
    if column not in df:
        return pd.Series(pd.NA, index=df.index, dtype="boolean")
    text = df[column].astype("string").str.strip()
    flags = text.map({"Yes": True, "No": False}).astype("boolean")
    for day, value in text[flags.isna() & text.notna()].items():
        issues.append(_issue("macrofactor", "unexpected_value", day.date(), name, value, ""))
    return flags


def build_nutrition(
    data: bytes, export_ts: datetime
) -> tuple[pd.DataFrame, pd.DataFrame, list[dict]]:
    """(daily_nutrition, MacroFactor scale weights, parse issues) from one food-log export."""
    return _nutrition_from_sheets(_read_sheets(data), export_ts)


def build_muscle_sets(sheets: dict[str, pd.DataFrame], export_ts: datetime) -> pd.DataFrame:
    """`mf_muscle_sets`, long: one row per date and muscle with sets. Blank cells have no row."""
    dated = _dated(sheets.get("Muscle Groups - Sets"), "Muscle Groups - Sets", [])
    columns = [c for c in dated.columns if str(c).endswith(_MUSCLE_SETS_SUFFIX)]
    if dated.empty or not columns:
        return _empty(MUSCLE_SET_COLUMNS)
    wide = pd.DataFrame({c.removesuffix(_MUSCLE_SETS_SUFFIX): _numbers(dated, c) for c in columns})
    long = wide.reset_index().melt("date", var_name="muscle", value_name="sets")
    long = long.dropna(subset=["sets"]).assign(export_ts=export_ts)
    return _finish(long, MUSCLE_SET_COLUMNS, ["date", "muscle"])


def _nutrition_from_sheets(
    sheets: dict[str, pd.DataFrame], export_ts: datetime
) -> tuple[pd.DataFrame, pd.DataFrame, list[dict]]:
    issues: list[dict] = []
    macros = _dated(sheets.get("Calories & Macros"), "Calories & Macros", issues)
    micros = _dated(sheets.get("Micronutrients"), "Micronutrients", issues)
    partial = _flag(
        _dated(sheets.get("Partial Logging"), "Partial Logging", issues),
        "Partial Logging",
        "Partial Logging",
        issues,
    )
    fasting = _flag(_dated(sheets.get("Fasting"), "Fasting", issues), "Fasting", "Fasting", issues)
    expenditure = _numbers(_dated(sheets.get("Expenditure"), "Expenditure", issues), "Expenditure")

    weights = _dated(sheets.get("Scale Weight"), "Scale Weight", issues)
    scale = pd.DataFrame(
        {
            "date": weights.index,
            "weight_kg": _numbers(weights, "Weight (kg)").to_numpy(),
            "body_fat_pct": _numbers(weights, "Fat Percent").to_numpy(),
            "export_ts": export_ts,
        }
    )
    scale = _finish(scale.dropna(subset=["weight_kg"]), SCALE_WEIGHT_COLUMNS, ["date"])

    logged = macros.index.union(fasting[fasting.fillna(False)].index)
    if logged.empty:
        return _empty(NUTRITION_COLUMNS), scale, issues
    days = pd.date_range(logged.min(), logged.max(), freq="D", name="date")
    kcal = _numbers(macros, "Calories (kcal)").reindex(days)
    grams = {
        name: _numbers(macros, f"{label} (g)").reindex(days)
        for name, label in (("protein_g", "Protein"), ("carbs_g", "Carbs"), ("fat_g", "Fat"))
    }
    alcohol = _numbers(micros, ALCOHOL_COLUMN).reindex(days).fillna(0)
    has_alcohol = ALCOHOL_COLUMN in micros
    is_fasting = fasting.reindex(days).fillna(False).astype(bool)
    is_partial = partial.reindex(days).fillna(False).astype(bool)
    no_macros = pd.concat(grams.values(), axis=1).fillna(0).eq(0).all(axis=1)

    # D15: a fasting day's zeros are real; an unflagged all-zero row is an unlogged day.
    missing = ~is_fasting & (kcal.isna() | ((kcal == 0) & no_macros))
    status = pd.Series("complete", index=days, dtype="string")
    status[is_partial] = "partial"
    status[missing] = "missing"
    status[is_fasting] = "fasting"
    kcal = kcal.mask(missing).mask(is_fasting & kcal.isna(), 0.0)
    macros_logged = (~((kcal > 0) & no_macros)).astype("boolean").mask(kcal.isna())
    for name, values in grams.items():
        values = values.mask(is_fasting & values.isna(), 0.0)
        grams[name] = values.mask(missing | ~macros_logged.fillna(False).astype(bool))
    explained = 4 * grams["protein_g"] + 4 * grams["carbs_g"] + 9 * grams["fat_g"] + 7 * alcohol
    unexplained = kcal - explained
    complete = (unexplained <= MACROS_COMPLETE_MAX_GAP * kcal).astype("boolean")
    complete = complete.mask(unexplained.isna())
    complete[macros_logged.eq(False).fillna(False).astype(bool)] = False

    daily = pd.DataFrame(
        {
            "date": days,
            "calories_kcal": kcal.to_numpy(),
            **{name: values.to_numpy() for name, values in grams.items()},
            "alcohol_g": (alcohol.mask(missing) if has_alcohol else alcohol * np.nan).to_numpy(),
            "log_status": status.to_numpy(),
            "macros_logged": macros_logged.to_numpy(),
            "kcal_unexplained": unexplained.to_numpy(),
            "macros_complete": complete.to_numpy(),
            "fasting": fasting.reindex(days).to_numpy(),
            # Runs past the last logged day in the sheet; only logged days' rows exist here.
            "expenditure_kcal": expenditure.reindex(days).to_numpy(),
            "export_ts": export_ts,
        }
    )
    return _finish(daily, NUTRITION_COLUMNS, ["date"]), scale, issues


def build_workouts(
    data: bytes, export_ts: datetime
) -> tuple[pd.DataFrame, pd.DataFrame, list[dict]]:
    """(mf_workouts, mf_sets, parse issues) from one workout export. Rows are never
    de-duplicated: identical rows are repeated identical sets."""
    issues: list[dict] = []
    raw = pd.read_csv(
        io.BytesIO(data), encoding="utf-8-sig", dtype=str, keep_default_na=False
    ).reset_index(drop=True)
    if raw.empty or "Date" not in raw:
        return _empty(WORKOUT_COLUMNS), _empty(SET_COLUMNS), issues

    def text(column: str) -> pd.Series:
        """A column's cells as stripped text; a missing column is all blank."""
        return raw[column].str.strip() if column in raw else pd.Series("", index=raw.index)

    dates = pd.to_datetime(raw["Date"], format="%Y-%m-%d", errors="coerce")
    for value in raw.loc[dates.isna(), "Date"]:
        issues.append(_issue("mf_sets", "unreadable_date", "", "Date", value, "row skipped"))

    def number(column: str) -> pd.Series:
        values = text(column)
        parsed = pd.to_numeric(values.replace("", None), errors="coerce").astype("float64")
        for row, value in values[parsed.isna() & values.ne("")].items():
            issues.append(
                _issue("mf_sets", "unreadable_number", f"line {row + 2}", column, value, "")
            )
        return parsed

    exercise_text = text("Exercise")
    group_tag = exercise_text.str.extract(_GROUP_TAG, expand=False).astype("string")
    exercise = exercise_text.str.replace(_GROUP_TAG, "", regex=True).str.strip()
    set_type_text = text("Set Type")
    side = set_type_text.str.extract(_SIDE, expand=False).astype("string")
    set_type = set_type_text.str.replace(_SIDE, "", regex=True).map(SET_TYPES).astype("string")
    for row, value in set_type_text[set_type.isna()].items():
        issues.append(
            _issue("mf_sets", "unknown_set_type", f"line {row + 2}", "Set Type", value, "")
        )

    distance_long = number("Distance long (km)")
    sets = pd.DataFrame(
        {
            "date": dates,
            "workout_name": text("Workout").replace("", None),
            "workout_duration_s": number("Workout Duration"),
            "exercise": exercise.replace("", None),
            "group_tag": group_tag,
            "set_type": set_type,
            "side": side,
            "weight_kg": number("Weight (kg)"),
            "reps": number("Reps"),
            "rir": number("RIR"),
            "duration_s": number("Duration"),
            "distance_m": number("Distance short (m)").fillna(distance_long * 1000),
            "base_weight_kg": number("Exercise Base Weight (kg)"),
            "export_ts": export_ts,
        }
    )[dates.notna()]
    if sets.empty:
        return _empty(WORKOUT_COLUMNS), _empty(SET_COLUMNS), issues

    # A workout = a contiguous run of rows with the same date, name and duration.
    key = sets[["date", "workout_name", "workout_duration_s"]].astype("string").fillna("")
    starts = key.ne(key.shift()).any(axis=1).astype(int)
    starts.iloc[0] = 1
    workout = starts.cumsum()
    sets["workout_index"] = starts.groupby(sets["date"]).cumsum() - 1
    sets["set_index"] = sets.groupby(workout).cumcount()

    by_workout = sets.groupby(workout, sort=False)
    counts = (
        sets.groupby([workout, "set_type"])
        .size()
        .unstack(fill_value=0)
        .reindex(columns=list(SET_TYPES.values()), fill_value=0)
    )
    workouts = pd.DataFrame(
        {
            "date": by_workout["date"].first(),
            "workout_index": by_workout["workout_index"].first(),
            "workout_name": by_workout["workout_name"].first(),
            "duration_s": by_workout["workout_duration_s"].first(),
            "exercises": by_workout["exercise"].nunique(),
            "sets": by_workout.size(),
            "export_ts": export_ts,
        }
    )
    for set_name in SET_TYPES.values():
        workouts[f"sets_{set_name}"] = counts[set_name].reindex(workouts.index).fillna(0)
    return (
        _finish(workouts, WORKOUT_COLUMNS, ["date", "workout_index"]),
        _finish(sets, SET_COLUMNS, ["date", "workout_index", "set_index"]),
        issues,
    )


# D70: what a new food-log export changed against the one before it.
EXPORT_CHANGES_COLUMNS = {
    "export_ts": "datetime64[us]",
    "previous_export_ts": "datetime64[us]",
    "days_compared": "Int64",  # dates in both exports
    "kcal_changed": "Int64",
    "status_changed": "Int64",
    "estimate_changed": "Int64",
    # Dates before the previous export's date, not usable there and usable now, by their age
    # (the previous export's date minus the day) at the previous export.
    "logged_later_1_2": "Int64",
    "logged_later_3_7": "Int64",
    "logged_later_8_plus": "Int64",
}
LOGGED_LATER_AGES = {
    "logged_later_1_2": (1, 2),
    "logged_later_3_7": (3, 7),
    "logged_later_8_plus": (8, None),
}
ESTIMATE_CHANGE_KCAL = 0.5


def food_log_exports(catalog: Catalog) -> list:
    """The stored food-log exports, oldest export time first; on a tie, in import order (so the
    last one is the export `latest_export` picks)."""
    fetches = [fetch for fetch in catalog.fetches(SOURCE, FOOD_LOG) if fetch.raw_path]
    return sorted(fetches, key=lambda fetch: datetime.fromisoformat(fetch.params["export_ts"]))


def compare_exports(previous: pd.DataFrame, newest: pd.DataFrame, previous_ts) -> dict:
    """The counts of `nutrition_export_changes` for two `daily_nutrition` tables (D70)."""
    both = previous.merge(newest, on="date", suffixes=("_old", "_new"))

    def changed(column: str, tolerance: float = 0.0) -> int:
        old, new = both[f"{column}_old"].astype("float64"), both[f"{column}_new"].astype("float64")
        one_side = old.isna() ^ new.isna()
        differs = (old - new).abs() > tolerance
        return int((one_side | differs.fillna(False)).sum())

    status = both["log_status_old"].astype("object") != both["log_status_new"].astype("object")
    counts = {
        "days_compared": len(both),
        "kcal_changed": changed("calories_kcal"),
        "status_changed": int(status.sum()),
        "estimate_changed": changed("expenditure_kcal", ESTIMATE_CHANGE_KCAL),
    }
    previous_date = pd.Timestamp(previous_ts).normalize()
    was_usable = previous.set_index("date")["log_status"].isin(USABLE_STATUSES)
    first = previous["date"].min() if len(previous) else previous_date
    later = newest[
        newest["log_status"].isin(USABLE_STATUSES)
        & (newest["date"] < previous_date)
        & (newest["date"] >= first)
    ]
    # Missing or partial there, or after its last row: not usable in the previous export.
    later = later[~was_usable.reindex(later["date"]).fillna(False).astype(bool).to_numpy()]
    age = (previous_date - later["date"]).dt.days
    for name, (low, high) in LOGGED_LATER_AGES.items():
        counts[name] = int(((age >= low) & ((age <= high) if high else True)).sum())
    return counts


def build_export_changes(
    store: RawStore, catalog: Catalog, newest: pd.DataFrame | None = None
) -> pd.DataFrame:
    """`nutrition_export_changes`: one row for the newest food-log export (empty without one).
    With a single export, every count is null: nothing to compare yet. `newest` may pass the
    newest export's `daily_nutrition`, already built, so it is not read twice."""
    exports = food_log_exports(catalog)
    if not exports:
        return _empty(EXPORT_CHANGES_COLUMNS)
    latest = exports[-1]
    latest_ts = datetime.fromisoformat(latest.params["export_ts"])
    row: dict = {"export_ts": latest_ts}
    if len(exports) > 1:
        before = exports[-2]
        before_ts = datetime.fromisoformat(before.params["export_ts"])
        if newest is None:
            newest = build_nutrition(store.read(latest.raw_path), latest_ts)[0]
        previous = build_nutrition(store.read(before.raw_path), before_ts)[0]
        row |= {"previous_export_ts": before_ts, **compare_exports(previous, newest, before_ts)}
    table = pd.DataFrame([row]).reindex(columns=list(EXPORT_CHANGES_COLUMNS))
    return table.astype(EXPORT_CHANGES_COLUMNS)


@dataclass
class MacroFactorTables:
    daily_nutrition: pd.DataFrame
    scale_weight: pd.DataFrame
    workouts: pd.DataFrame
    sets: pd.DataFrame
    muscle_sets: pd.DataFrame
    issues: list[dict]


def build_macrofactor(store: RawStore, catalog: Catalog) -> MacroFactorTables:
    """All MacroFactor tables; empty tables (and no issues) when nothing was imported."""
    issues: list[dict] = []
    daily, scale = _empty(NUTRITION_COLUMNS), _empty(SCALE_WEIGHT_COLUMNS)
    workouts, sets = _empty(WORKOUT_COLUMNS), _empty(SET_COLUMNS)
    muscle_sets = _empty(MUSCLE_SET_COLUMNS)
    if food := latest_export(store, catalog, FOOD_LOG):
        sheets = _read_sheets(food.data)
        daily, scale, found = _nutrition_from_sheets(sheets, food.export_ts)
        muscle_sets = build_muscle_sets(sheets, food.export_ts)
        issues += found
    if log := latest_export(store, catalog, WORKOUTS):
        workouts, sets, found = build_workouts(log.data, log.export_ts)
        issues += found
    return MacroFactorTables(daily, scale, workouts, sets, muscle_sets, issues)
