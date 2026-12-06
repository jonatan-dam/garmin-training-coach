"""Nutrition features, version 1 (M10, D65, D66, D68): `nutrition_features`.

One row per date of `daily_nutrition`. Every value uses only the window ending on its own date
(trailing, day D included), so changing anything after D leaves D's row unchanged.

The rules are fixed in `docs/preregistration/m10.md` (sections 1, 3 and 5), written before
anything compared food with recovery. They are constants here, not settings in config.toml,
because settings invite tuning after seeing results. A change is a new version in that note,
with a date and a reason, and results name the version they were computed with.

These equal the Nutrition page's lines on every date (D49); a test checks it.
"""

from __future__ import annotations

import pandas as pd

NUTRITION_FEATURES_VERSION = 1

# Section 1: a usable day is complete or fasting; a fasting day's zeros are real zeros.
USABLE_STATUSES = ("complete", "fasting")
# Section 3: (window days, minimum values).
KCAL_SHORT = (7, 5)
KCAL_LONG = (28, 20)
MACROS = (28, 20)
COUNT_WINDOWS = (7, 28)
# Section 5: a prediction on the morning of P reads the row for P-2 (D68).
READ_DAYS_BACK = 2
# Section 5: M11's nutrition set; nothing else from this table enters its model with nutrition.
M11_NUTRITION_SET = ("kcal_28d", "kcal_7d_vs_28d", "protein_28d", "days_logged_7")

NUTRITION_FEATURE_COLUMNS = {
    "date": "datetime64[us]",
    "days_logged_7": "Int64",
    "days_logged_28": "Int64",
    "kcal_7d": "float64",
    "kcal_28d": "float64",
    "kcal_7d_vs_28d": "float64",
    "protein_28d": "float64",  # the macro means are lower bounds: quick-adds carry none (M5)
    "carbs_28d": "float64",
    "fat_28d": "float64",
    "macros_complete_share_28d": "float64",
    "alcohol_day": "boolean",
    "export_ts": "datetime64[us]",
}
_MACRO_COLUMNS = {"protein_28d": "protein_g", "carbs_28d": "carbs_g", "fat_28d": "fat_g"}


def _empty() -> pd.DataFrame:
    return pd.DataFrame(columns=list(NUTRITION_FEATURE_COLUMNS)).astype(NUTRITION_FEATURE_COLUMNS)


def _mean(values: pd.Series, window: tuple[int, int]) -> pd.Series:
    """The mean of the values present in the window; null below the minimum, never 0."""
    days, minimum = window
    return values.rolling(days, min_periods=minimum).mean()


def _float(column: pd.Series) -> pd.Series:
    """Numbers or booleans as floats, with every kind of null as NaN."""
    return pd.Series(column.to_numpy(dtype="float64", na_value=float("nan")), index=column.index)


def build_nutrition_features(daily_nutrition: pd.DataFrame) -> pd.DataFrame:
    """`nutrition_features` from `daily_nutrition` (a pure function, no journal needed)."""
    if daily_nutrition.empty:
        return _empty()
    daily = daily_nutrition.drop_duplicates("date", keep="last").sort_values("date")
    dates = pd.DatetimeIndex(daily["date"])
    table = daily.set_index("date").reindex(pd.date_range(dates.min(), dates.max(), freq="D"))
    usable = table["log_status"].isin(USABLE_STATUSES).fillna(False).astype(bool)
    macro_day = usable & table["macros_logged"].fillna(False).astype(bool)

    out = pd.DataFrame(index=table.index)
    for days in COUNT_WINDOWS:
        out[f"days_logged_{days}"] = usable.astype("int64").rolling(days, min_periods=1).sum()
    kcal = _float(table["calories_kcal"]).where(usable)
    out["kcal_7d"] = _mean(kcal, KCAL_SHORT)
    out["kcal_28d"] = _mean(kcal, KCAL_LONG)
    out["kcal_7d_vs_28d"] = out["kcal_7d"] - out["kcal_28d"]
    for name, column in _MACRO_COLUMNS.items():
        out[name] = _mean(_float(table[column]).where(macro_day), MACROS)
    complete = _float(table["macros_complete"]).where(macro_day)
    out["macros_complete_share_28d"] = _mean(complete, MACROS)
    if "alcohol_g" in table:  # tables built before M10 have no alcohol column
        alcohol = _float(table["alcohol_g"])
        known = usable & alcohol.notna()
        out["alcohol_day"] = (alcohol > 0).astype("boolean").where(known)
    else:
        out["alcohol_day"] = pd.NA
    out["export_ts"] = table["export_ts"]
    out = out.reindex(dates).rename_axis("date").reset_index()
    out["date"] = out["date"].astype("datetime64[us]")
    return out[list(NUTRITION_FEATURE_COLUMNS)].astype(NUTRITION_FEATURE_COLUMNS)


def nutrition_row_for_morning(features: pd.DataFrame, morning) -> pd.DataFrame:
    """The one row a prediction made on the morning of `morning` may use: the row dated two days
    before (D68), never a later one. Without that row: an all-null row with that date."""
    day = pd.Timestamp(morning).normalize() - pd.Timedelta(days=READ_DAYS_BACK)
    return row_for_date(features, day, NUTRITION_FEATURE_COLUMNS)


def row_for_date(table: pd.DataFrame, day: pd.Timestamp, columns: dict[str, str]) -> pd.DataFrame:
    """One row of `table` for `day` with the table's columns and types; all null if absent."""
    found = table[table["date"] == day]
    if len(found):
        return found.tail(1).reset_index(drop=True)[list(columns)].astype(columns)
    row = pd.DataFrame({"date": [day]}).reindex(columns=list(columns))
    return row.astype(columns)
