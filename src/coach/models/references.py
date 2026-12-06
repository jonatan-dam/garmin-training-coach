"""The two naive references, version 1 (D75; docs/preregistration/m11.md, section 6).

A prediction anyone could make without a model. A model is worth having only if it beats both.

- `usual`: T1, the median rating of the check-ins dated P-28 .. P-1 when there are at least 14
  (M7's usual for the journal), else the median of all earlier check-ins; T2, 0 (the score's own
  usual).
- `yesterday`: T1, P-1's rating, else the latest rating dated P-7 .. P-2, else `usual`; T2, the
  HRV score on P-1, else 0.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from coach.features.recovery import JOURNAL_MIN_ENTRIES, JOURNAL_WINDOW
from coach.models.inputs import RATING, Target

YESTERDAY_DAYS = 7


def _usual_rating(ratings: pd.Series, day: pd.Timestamp) -> float:
    earlier = ratings[ratings.index < day]
    recent = earlier[earlier.index >= day - pd.Timedelta(days=JOURNAL_WINDOW)]
    if len(recent) >= JOURNAL_MIN_ENTRIES:
        return float(np.median(recent.to_numpy()))
    return float(np.median(earlier.to_numpy())) if len(earlier) else np.nan


def _yesterday_rating(ratings: pd.Series, day: pd.Timestamp, usual: float) -> float:
    week = ratings[
        (ratings.index < day) & (ratings.index >= day - pd.Timedelta(days=YESTERDAY_DAYS))
    ]
    return float(week.iloc[-1]) if len(week) else usual


def references(target: Target, values: pd.Series, dates) -> pd.DataFrame:
    """`usual` and `yesterday` for each date in `dates`. `values` is every target row by date
    (the check-ins for T1, the scored nights for T2); only rows before each date are read."""
    days = pd.DatetimeIndex(dates)
    values = values.sort_index()
    if target.key == RATING.key:
        usual = np.array([_usual_rating(values, day) for day in days], dtype="float64")
        yesterday = np.array(
            [_yesterday_rating(values, day, u) for day, u in zip(days, usual, strict=True)],
            dtype="float64",
        )
    else:
        usual = np.zeros(len(days), dtype="float64")
        previous = values.reindex(days - pd.Timedelta(days=1)).to_numpy(dtype="float64")
        yesterday = np.where(np.isnan(previous), 0.0, previous)
    return pd.DataFrame({"date": days, "usual": usual, "yesterday": yesterday})
