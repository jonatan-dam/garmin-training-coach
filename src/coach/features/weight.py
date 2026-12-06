"""Weight features, version 1 (M10, D67): `weight_features`.

Body weight is a body measure, not nutrition (D13), so these stay in M11's baseline. One row per
date from the first weigh-in to the last, from `daily_body_weight` (MacroFactor's weigh-in, else
Garmin's). Trailing windows only, day D included.

The rules are fixed in `docs/preregistration/m10.md` (section 4), whose version 1 covers the
nutrition and the weight features. Constants, not settings: a change is a new version there.
`weight_7d` equals the dashboard's 7-day weight mean on every date.
"""

from __future__ import annotations

import pandas as pd

from coach.features.nutrition import NUTRITION_FEATURES_VERSION, row_for_date

WEIGHT_FEATURES_VERSION = NUTRITION_FEATURES_VERSION  # one version for both (the note's)
WEIGHT_WINDOW = (7, 3)  # (days, minimum weigh-ins)
CHANGE_DAYS = 28
# Section 5: a prediction on the morning of P reads the row for P-1 (D31, unchanged).
READ_DAYS_BACK = 1

WEIGHT_FEATURE_COLUMNS = {
    "date": "datetime64[us]",
    "weigh_ins_7": "Int64",
    "weight_7d": "float64",
    "weight_change_28d": "float64",  # kg: weight_7d on D minus weight_7d on D-28
}


def build_weight_features(daily_body_weight: pd.DataFrame | None) -> pd.DataFrame:
    """`weight_features` from `daily_body_weight` (empty without weigh-ins)."""
    if daily_body_weight is None or daily_body_weight.empty:
        return pd.DataFrame(columns=list(WEIGHT_FEATURE_COLUMNS)).astype(WEIGHT_FEATURE_COLUMNS)
    series = pd.Series(
        daily_body_weight["weight_kg"].astype("float64").to_numpy(),
        index=pd.DatetimeIndex(daily_body_weight["date"]),
    )
    series = series[~series.index.duplicated(keep="last")].sort_index()
    daily = series.reindex(pd.date_range(series.index.min(), series.index.max(), freq="D"))
    days, minimum = WEIGHT_WINDOW
    mean = daily.rolling(days, min_periods=minimum).mean()
    out = pd.DataFrame(
        {
            "date": daily.index.astype("datetime64[us]"),
            "weigh_ins_7": daily.notna()
            .astype("int64")
            .rolling(days, min_periods=1)
            .sum()
            .to_numpy(),
            "weight_7d": mean.to_numpy(),
            "weight_change_28d": (mean - mean.shift(CHANGE_DAYS)).to_numpy(),
        }
    )
    return out.astype(WEIGHT_FEATURE_COLUMNS).reset_index(drop=True)


def weight_row_for_morning(features: pd.DataFrame, morning) -> pd.DataFrame:
    """The one row a prediction made on the morning of `morning` may use: the day before's.
    Without that row: an all-null row with that date."""
    day = pd.Timestamp(morning).normalize() - pd.Timedelta(days=READ_DAYS_BACK)
    return row_for_date(features, day, WEIGHT_FEATURE_COLUMNS)
