"""MacroFactor exports, built only from inspected real samples (roadmap, M5 Step 0 findings).

Two separate exports, both named ``MacroFactor-<YYYYMMDDHHMMSS>.<ext>``:
the food log (``.xlsx``, many sheets) and the workout log (``.csv``, one row per set).
"""

from __future__ import annotations

import re
from datetime import datetime

SOURCE = "macrofactor"
FOOD_LOG = "food_log"  # .xlsx
WORKOUTS = "workouts"  # .csv
KIND_BY_SUFFIX = {".xlsx": FOOD_LOG, ".csv": WORKOUTS}

# Sheets read from the food log, with the columns used from each. Every other sheet stays
# in the raw file only (User Profile holds personal identifiers and is never read).
FOOD_LOG_SHEETS: dict[str, tuple[str, ...]] = {
    "Calories & Macros": ("Date", "Calories (kcal)", "Fat (g)", "Carbs (g)", "Protein (g)"),
    "Micronutrients": ("Date", "Alcohol (g)"),
    "Scale Weight": ("Date", "Weight (kg)", "Fat Percent"),
    "Partial Logging": ("Date", "Partial Logging"),
    "Fasting": ("Date", "Fasting"),
    "Expenditure": ("Date", "Expenditure"),  # D51: display only, never a model feature
    "Muscle Groups - Sets": ("Date",),  # one `<muscle> (sets)` column per muscle (D50)
}

# Read only by `coach exercises`, to classify lifts (D50). Their columns are `<exercise> (kg)` and
# `<muscle> (kg)`; `Custom Exercises` states its lifts' muscles and body weight outright.
EXERCISE_VOLUME_SHEET = "Exercises - Total Volume"
MUSCLE_VOLUME_SHEET = "Muscle Groups - Volume"
CUSTOM_EXERCISES_SHEET = "Custom Exercises"
EXERCISE_SHEETS = (EXERCISE_VOLUME_SHEET, MUSCLE_VOLUME_SHEET, CUSTOM_EXERCISES_SHEET)

WORKOUT_COLUMNS = (
    "Date",
    "Workout Duration",
    "Workout",
    "Exercise",
    "Exercise Base Weight (kg)",
    "Set Type",
    "Weight (kg)",
    "Reps",
    "RIR",
    "Duration",
    "Distance short (m)",
    "Distance long (km)",
)

_NAME = re.compile(r"MacroFactor-(\d{14})\.(xlsx|csv)", re.IGNORECASE)


def export_time(filename: str) -> datetime | None:
    """Export time from the file name (phone-local time, no zone), or None if not an export."""
    match = _NAME.fullmatch(filename)
    if not match:
        return None
    return datetime.strptime(match.group(1), "%Y%m%d%H%M%S")
