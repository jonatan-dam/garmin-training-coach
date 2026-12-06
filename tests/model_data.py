"""Made-up processed tables for M11's tests. NOTHING HERE IS REAL.

`frames` builds the six tables of docs/preregistration/m11.md (section 2) directly, with only
the columns M11 reads (the food and weight tables carry all their columns, as their helpers
need). `athlete` makes a synthetic athlete whose rating is built from known inputs, so the
machinery can be checked; it tunes nothing.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from coach.analysis.views import Tables
from coach.features.nutrition import NUTRITION_FEATURE_COLUMNS
from coach.features.weight import WEIGHT_FEATURE_COLUMNS

METRICS = ("hrv_last_night_avg", "sleep_s", "rhr_bpm", "stress_avg")


def day(text: str) -> pd.Timestamp:
    return pd.Timestamp(text)


def baseline(dates, **columns) -> pd.DataFrame:
    """`recovery_baseline` rows: columns named `<metric>` (score) or `<metric>_trend`."""
    dates = pd.DatetimeIndex(dates)
    parts = []
    for metric in METRICS:
        score = columns.get(metric)
        trend = columns.get(f"{metric}_trend")
        if score is None and trend is None:
            continue
        parts.append(
            pd.DataFrame(
                {
                    "date": dates.astype("datetime64[us]"),
                    "metric": metric,
                    "score": np.nan if score is None else np.asarray(score, dtype="float64"),
                    "trend_score": np.nan if trend is None else np.asarray(trend, dtype="float64"),
                }
            )
        )
    frame = pd.concat(parts, ignore_index=True)
    return frame.astype({"metric": "string", "score": "float64", "trend_score": "float64"})


def load(dates, trimp, sessions=None, covered=None) -> pd.DataFrame:
    """`daily_load` with TRIMP, its 7/28-day sums (no coverage rule here), strength sessions and
    `days_covered_7`."""
    dates = pd.DatetimeIndex(dates)
    trimp = pd.Series(np.asarray(trimp, dtype="float64"), index=dates)
    n = len(dates)
    return pd.DataFrame(
        {
            "date": dates.astype("datetime64[us]"),
            "total_trimp": trimp.to_numpy(),
            "total_trimp_7d": trimp.rolling(7, min_periods=1).sum().to_numpy(),
            "total_trimp_28d": trimp.rolling(28, min_periods=1).sum().to_numpy(),
            "strength_sessions": pd.array(
                np.zeros(n, dtype="int64") if sessions is None else sessions, dtype="Int64"
            ),
            "days_covered_7": pd.array(
                np.minimum(np.arange(1, n + 1), 7) if covered is None else covered, dtype="Int64"
            ),
        }
    )


def journal(dates, ratings, saw_first=None) -> pd.DataFrame:
    dates = pd.DatetimeIndex(dates)
    return pd.DataFrame(
        {
            "entry_date": dates.astype("datetime64[ns]"),
            "recovery": pd.array(ratings, dtype="Int64"),
            "illness": pd.array(["none"] * len(dates), dtype="string"),
            "saw_garmin_first": pd.array(
                saw_first if saw_first is not None else ["no"] * len(dates), dtype="string"
            ),
        }
    )


def flags(dates, illness) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": pd.DatetimeIndex(dates).astype("datetime64[us]"),
            "illness": pd.array(illness, dtype="string"),
        }
    )


def nutrition_features(dates, **columns) -> pd.DataFrame:
    """`nutrition_features` with every column; unnamed ones null, `days_logged_7` 7."""
    dates = pd.DatetimeIndex(dates)
    frame = pd.DataFrame({"date": dates.astype("datetime64[us]")})
    for name in list(NUTRITION_FEATURE_COLUMNS)[1:]:
        frame[name] = columns.get(name, np.nan)
    if "days_logged_7" not in columns:
        frame["days_logged_7"] = 7
    frame["export_ts"] = columns.get("export_ts", dates.max() + pd.Timedelta(days=3))
    frame["alcohol_day"] = pd.NA
    return frame.astype(NUTRITION_FEATURE_COLUMNS)


def weight_features(dates, weight_7d, change=None) -> pd.DataFrame:
    dates = pd.DatetimeIndex(dates)
    frame = pd.DataFrame(
        {
            "date": dates.astype("datetime64[us]"),
            "weigh_ins_7": 7,
            "weight_7d": np.asarray(weight_7d, dtype="float64"),
            "weight_change_28d": np.nan if change is None else np.asarray(change, dtype="float64"),
        }
    )
    return frame.astype(WEIGHT_FEATURE_COLUMNS)


def daily_nutrition(dates) -> pd.DataFrame:
    """Only its presence is read (section 10)."""
    return pd.DataFrame({"date": pd.DatetimeIndex(dates).astype("datetime64[us]")})


def tables(**frames) -> Tables:
    return Tables(frames={name: frame for name, frame in frames.items() if frame is not None})


def athlete(
    seed: int = 3,
    days: int = 450,
    start: str = "2025-08-04",
    food_weight: float = 0.0,
    rating_noise: float = 0.5,
) -> Tables:
    """A synthetic athlete, checked in every day. The rating on P is built from inputs known on
    the morning of P (last night's HRV and sleep scores, the day before's TRIMP), plus noise;
    with `food_weight`, also from the 28-day kcal two days back. Food is logged throughout."""
    rng = np.random.default_rng(seed)
    dates = pd.date_range(start, periods=days, freq="D")
    hrv = rng.normal(0, 1, days)
    sleep = rng.normal(0, 1, days)
    rhr = 0.6 * hrv + rng.normal(0, 0.8, days)
    stress = rng.normal(0, 1, days)
    trend = pd.Series(hrv).rolling(7, min_periods=1).mean().to_numpy()
    trimp = rng.gamma(2.0, 30.0, days)
    kcal = 3000 + np.cumsum(rng.normal(0, 25, days))
    kcal_z = (kcal - kcal.mean()) / kcal.std()
    rating = (
        6.0
        - 1.2 * hrv
        - 0.8 * sleep
        - 0.01 * (np.roll(trimp, 1) - 60)
        + food_weight * np.roll(kcal_z, 2)
        + rng.normal(0, rating_noise, days)
    )
    rating = np.clip(np.round(rating), 0, 10).astype("int64")
    weights = 80 + np.cumsum(rng.normal(0, 0.05, days))
    return tables(
        recovery_baseline=baseline(
            dates,
            hrv_last_night_avg=hrv,
            hrv_last_night_avg_trend=trend,
            sleep_s=sleep,
            rhr_bpm=rhr,
            stress_avg=stress,
        ),
        daily_load=load(dates, trimp, sessions=(dates.day_of_week.isin([0, 3])).astype("int64")),
        journal_morning=journal(dates, rating),
        daily_flags=flags(dates, ["none"] * days),
        nutrition_features=nutrition_features(
            dates,
            kcal_28d=kcal,
            kcal_7d_vs_28d=rng.normal(0, 100, days),
            protein_28d=160 + rng.normal(0, 5, days),
        ),
        weight_features=weight_features(dates, weights, rng.normal(0, 0.3, days)),
        daily_nutrition=daily_nutrition(dates),
    )
