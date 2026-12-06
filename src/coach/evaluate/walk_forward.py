"""Walk-forward by week, version 1 (D76; docs/preregistration/m11.md, section 7).

Train on every row before a week, predict that week, then add the week and repeat: every
prediction is on days the models have not seen.

- A week runs Monday to Sunday, and is finished when its Sunday is before the run's local date.
- The first test week of a target is the first week whose Monday has at least 28 rows of that
  target dated before it. Test weeks are every finished week from there on.
- Before each test week, both models are fitted on all rows of the target dated before its
  Monday (fill values and scaling included), and each row of the week is predicted once.
- Windows: T1 (1); T2 history (2), the weeks with a Monday up to 2 Nov 2026, a lead only; and
  T2 forward (3), from Monday 9 Nov 2026, a test whose fits use all earlier nights.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from coach.analysis.views import monday_of
from coach.models import ridge
from coach.models.inputs import RATING, T2_FORWARD_FROM, T2_HISTORY_LAST, Target, target_rows
from coach.models.references import references

MIN_TRAINING_ROWS = 28
WEEK = pd.Timedelta(days=7)


@dataclass(frozen=True)
class Window:
    w: int  # the note's window number, part of each range's seed
    name: str
    role: str
    closed: bool  # T2 history ends on 2 Nov 2026: its last stretch is "incomplete", not "so far"


T1_WINDOW = Window(1, "T1", "test", False)
T2_HISTORY = Window(2, "T2 history", "a lead, not a test", True)
T2_FORWARD = Window(3, "T2 forward", "test", False)


def windows_of(target: Target) -> tuple[Window, ...]:
    return (T1_WINDOW,) if target.key == RATING.key else (T2_HISTORY, T2_FORWARD)


def in_window(window: Window, monday: pd.Timestamp) -> bool:
    if window.w == T2_HISTORY.w:
        return monday <= T2_HISTORY_LAST
    if window.w == T2_FORWARD.w:
        return monday >= T2_FORWARD_FROM
    return True


def first_test_week(dates) -> pd.Timestamp | None:
    """The first Monday with at least 28 target rows dated before it."""
    days = pd.DatetimeIndex(dates).sort_values()
    if len(days) < MIN_TRAINING_ROWS:
        return None
    return monday_of(days[MIN_TRAINING_ROWS - 1]) + WEEK  # the first Monday after the 28th row


def test_weeks(dates, today) -> list[pd.Timestamp]:
    """Every finished week (its Sunday before `today`) from the first test week on, by Monday."""
    first = first_test_week(dates)
    if first is None:
        return []
    today = pd.Timestamp(today).normalize()
    weeks = []
    monday = first
    while monday + pd.Timedelta(days=6) < today:
        weeks.append(monday)
        monday += WEEK
    return weeks


@dataclass(frozen=True)
class WalkForward:
    target: Target
    rows: pd.DataFrame  # every target row with its inputs (models.inputs.target_rows)
    first_week: pd.Timestamp | None
    weeks: tuple[pd.Timestamp, ...]  # the finished test weeks, by Monday
    # One row per test row: date, week, target, usual, yesterday, without_food, with_food (NaN
    # when the model with food is not fitted), food_covered, food_full.
    predictions: pd.DataFrame
    fits: tuple[tuple[pd.Timestamp, ridge.FittedModel, ridge.FittedModel | None], ...]


PREDICTION_COLUMNS = (
    "date",
    "week",
    "target",
    "usual",
    "yesterday",
    "without_food",
    "with_food",
    "food_covered",
    "food_full",
)


def _empty_predictions() -> pd.DataFrame:
    frame = pd.DataFrame({name: pd.Series(dtype="float64") for name in PREDICTION_COLUMNS})
    frame["date"] = pd.Series(dtype="datetime64[ns]")
    frame["week"] = pd.Series(dtype="datetime64[ns]")
    frame["food_covered"] = pd.Series(dtype="bool")
    frame["food_full"] = pd.Series(dtype="bool")
    return frame


def fit_both(
    target: Target, training: pd.DataFrame, with_food: bool
) -> tuple[ridge.FittedModel, ridge.FittedModel | None]:
    """The model without food and, when asked, the same model with the four food inputs."""
    without = ridge.fit(training, target.inputs, target.clip)
    food = ridge.fit(training, target.food_model_inputs, target.clip) if with_food else None
    return without, food


def walk_forward(target: Target, tables, today, with_food: bool = True) -> WalkForward:
    """Section 7 for one target. `with_food` False skips the model with food (no food log)."""
    rows = target_rows(target, tables)
    weeks = test_weeks(rows["date"], today)
    reference = references(target, rows.set_index("date")["target"], rows["date"])
    rows_week = monday_of(rows["date"])
    parts, fits = [], []
    for monday in weeks:
        in_week = (rows_week == monday).to_numpy()
        if not in_week.any():
            continue
        training = rows[(rows["date"] < monday).to_numpy()]
        without, food = fit_both(target, training, with_food)
        fits.append((monday, without, food))
        test = rows[in_week]
        part = pd.DataFrame(
            {
                "date": test["date"].to_numpy(),
                "week": monday,
                "target": test["target"].to_numpy(),
                "usual": reference["usual"].to_numpy()[in_week],
                "yesterday": reference["yesterday"].to_numpy()[in_week],
                "without_food": without.predict(test),
                "with_food": food.predict(test) if food else np.full(len(test), np.nan),
                "food_covered": test["food_covered"].to_numpy(dtype=bool),
                "food_full": test["food_full"].to_numpy(dtype=bool),
            }
        )
        parts.append(part)
    predictions = (pd.concat(parts, ignore_index=True) if parts else _empty_predictions())[
        list(PREDICTION_COLUMNS)
    ]
    first = first_test_week(rows["date"])
    return WalkForward(target, rows, first, tuple(weeks), predictions, tuple(fits))


def weights_fit(
    result: WalkForward, with_food: bool
) -> tuple[int, pd.Timestamp, ridge.FittedModel, ridge.FittedModel | None] | None:
    """Section 10's weights: both models fitted on all rows dated before the Monday after the
    last finished test week. None without a finished test week."""
    if not result.weeks:
        return None
    end = result.weeks[-1] + WEEK
    training = result.rows[(result.rows["date"] < end).to_numpy()]
    without, food = fit_both(result.target, training, with_food)
    return len(training), end - pd.Timedelta(days=1), without, food
