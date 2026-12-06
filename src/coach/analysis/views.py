"""What the dashboard's pages show: processed tables → plain data (M8, D44, D46–D51).

Plain pandas, no Streamlit, so every rule here can be tested with hand-computed numbers. The
display calculations are for reading only, never for models, and live nowhere else:

- A week runs Monday to Sunday. Its total needs ≥ 6 of 7 observed days (D34); the week still
  running is shown as "so far", and the coverage rule waits until it ends.
- Missing stays missing: null is never turned into 0, and 0 is never turned into null.
- A strength session without sets (MacroFactor's, or the app's log from the strength planner's
  switch, D103) is counted, not guessed: "14 sets + 1 session without set data".
- Nutrition is shown as trends only (D31), over `complete` and `fasting` days.

`today_view` returns JSON-friendly plain data, because the phone view (M8b) will publish it.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from coach.analysis.deviations import FLAGGED, LABELS, context_rates
from coach.features.config import (
    GROUPS,
    MUSCLES_BY_REGION,
    RUN_ALL_MEMBERS,
    RecoveryConfig,
)
from coach.recommend.card import answers_from_row, resolve
from coach.recommend.texts import OUTCOME_WORDS

TABLE_FILES = {
    "daily_wellness": "daily_wellness.parquet",
    "session_load": "session_load.parquet",
    "daily_load": "daily_load.parquet",
    "daily_flags": "daily_flags.parquet",
    "recovery_baseline": "recovery_baseline.parquet",
    "daily_recovery": "daily_recovery.parquet",
    "daily_nutrition": "daily_nutrition.parquet",
    "daily_body_weight": "daily_body_weight.parquet",
    "nutrition_export_changes": "nutrition_export_changes.parquet",
    "mf_workouts": "mf_workouts.parquet",
    "mf_sets": "mf_sets.parquet",
    "mf_muscle_sets": "mf_muscle_sets.parquet",
    "journal_morning": "journal_morning.parquet",
    "journal_sessions": "journal_sessions.parquet",
    "validation_report": "validation_report.parquet",
    "coverage": "coverage.parquet",
    "activity_workouts": "activity_workouts.parquet",
    "referee": "referee.parquet",
    "strength_log": "strength_log.parquet",  # M15: the sets logged on the phone (D103)
    "micro_sessions": "micro_sessions.parquet",  # D109: the office micro-sessions
}
READ_RETRY_DELAY_S = 0.2

FETCH = "coach fetch"
JOURNAL_SYNC = "coach journal sync"
IMPORT_MACROFACTOR = "coach import-macrofactor"

METRIC_ORDER = tuple(LABELS)
METRIC_UNIT = {
    "hrv_last_night_avg": "HRV",  # the spec states no unit
    "rhr_bpm": "bpm",
    "sleep_s": "h",
    "stress_avg": "Garmin stress",
    "body_battery_max": "Body Battery",
}
WORSE_DIRECTION = {
    "hrv_last_night_avg": "lower than usual",
    "rhr_bpm": "higher than usual",
    "sleep_s": "shorter than usual",
    "stress_avg": "higher than usual",
}
LAST_NIGHT_METRICS = ("hrv_last_night_avg", "sleep_s")
WHOLE_DAY_METRICS = ("rhr_bpm", "stress_avg")
UNFINISHED_METRICS = ("rhr_bpm", "stress_avg", "body_battery_max")
WELLNESS_VALUE_COLUMNS = (
    "hrv_last_night_avg",
    "hrv_status",
    "sleep_s",
    "rhr_bpm",
    "stress_avg",
    "body_battery_max",
)

SPORT_LABELS = {
    "run": "Run",
    "trail_run": "Trail run",
    "ride": "Ride",
    "strength": "Strength",
    "cardio": "Cardio",
    "climb": "Climbing",
    "walk_hike": "Walk or hike",
    "other": "Other",
}
# The weekly chart folds the 8 groups to 6; the table keeps all 8.
FOLDED_GROUPS = {
    "Running": ("run", "trail_run"),
    "Strength": ("strength",),
    "Cardio": ("cardio",),
    "Walk & hike": ("walk_hike",),
    "Ride": ("ride",),
    "Other": ("other", "climb"),
}
# D109: the micro-sessions' estimated load, its own labelled part beside the measured TRIMP.
MICRO_GROUP = "Micro-sessions (estimated)"
MICRO_LABEL = "Micro-session"  # a session's sport on the day view (D109)
WEEK_COVERAGE_DAYS = 6
MONTH_COVERAGE_DAYS = 24
TRAINING_RANGES = {"12 weeks": 12, "26 weeks": 26, "52 weeks": 52, "This watch": None, "All": None}
RECOVERY_RANGES = {"30 days": 30, "90 days": 90, "This watch": None, "All": None}
NUTRITION_RANGES = {"26 weeks": 26, "52 weeks": 52, "All": None}
DEFAULT_TRAINING_RANGE = "26 weeks"
DEFAULT_RECOVERY_RANGE = "90 days"
DEFAULT_NUTRITION_RANGE = "52 weeks"
ZONES = {
    "z1 < 60 %": "time_in_zone_1_s",
    "z2 60-70 %": "time_in_zone_2_s",
    "z3 70-80 %": "time_in_zone_3_s",
    "z4 80-90 %": "time_in_zone_4_s",
    "z5 >= 90 %": "time_in_zone_5_s",
}
TONNAGE_PARTS = {
    "Lower body": "mf_tonnage_lower_kg",
    "Upper body": "mf_tonnage_upper_kg",
    "Other": "mf_tonnage_other_kg",
    "Unmapped": "mf_tonnage_unmapped_kg",
}
FEET_KINDS = ("Running", "Hiking", "Walking")
USABLE_STATUSES = ("complete", "fasting")  # D49: a fasting day is a real 0
CALORIES_SHORT_DAYS, CALORIES_SHORT_MIN = 7, 5
CALORIES_LONG_DAYS, CALORIES_LONG_MIN = 28, 20
MACRO_DAYS, MACRO_MIN = 28, 20
WEIGHT_DAYS, WEIGHT_MIN = 7, 3
ENERGY_WEEK_MIN_DAYS = 5
MUSCLE_TABLE_WEEKS = 12
JOURNAL_MILESTONES = (14, 60)  # M7: differences from usual; the review of the window
ILLNESS_TEXT = {
    "none": "none",
    "above_neck": "above the neck",
    "below_neck_or_fever": "below the neck or fever",
}
INJURY_TEXT = {"none": "none", "niggle": "niggle", "limits": "limits", "prevents": "prevents"}
LOGGED_INJURY = ("limits", "prevents")


# --- reading ---------------------------------------------------------------------------------


@dataclass
class Tables:
    frames: dict[str, pd.DataFrame] = field(default_factory=dict)
    busy: list[str] = field(default_factory=list)  # could not be read twice: being rewritten

    def get(self, name: str) -> pd.DataFrame | None:
        """The table, or None if it is missing or has no rows: that section's empty state."""
        frame = self.frames.get(name)
        return None if frame is None or frame.empty else frame

    @property
    def nothing_built(self) -> bool:
        return not self.frames and not self.busy


def load_tables(
    processed_dir: Path,
    sleep: Callable[[float], None] = time.sleep,
    files: dict[str, str] | None = None,
) -> Tables:
    """Every table, fresh (or only `files`, name → file name). A read that fails while a rebuild
    replaces the file is retried once; after a second failure the table counts as busy, and the
    page says to reload."""
    tables = Tables()
    for name, filename in (TABLE_FILES if files is None else files).items():
        path = processed_dir / filename
        if not path.exists():
            continue
        try:
            tables.frames[name] = pd.read_parquet(path, engine="pyarrow")
        except (OSError, ValueError):  # Arrow's errors derive from these
            sleep(READ_RETRY_DELAY_S)
            try:
                tables.frames[name] = pd.read_parquet(path, engine="pyarrow")
            except (OSError, ValueError):
                tables.busy.append(name)
    return tables


# --- text ------------------------------------------------------------------------------------


def date_text(day) -> str:
    day = pd.Timestamp(day)
    return f"{day.day} {day:%b}"


def day_text(day) -> str:
    day = pd.Timestamp(day)
    return f"{day:%a} {day.day} {day:%b}"


def age_text(days: int) -> str:
    if days == 0:
        return "today"
    if days == 1:
        return "yesterday"
    return f"{days} days ago"


def duration_text(seconds) -> str:
    if pd.isna(seconds):
        return "-"
    minutes = round(float(seconds) / 60)
    return f"{minutes // 60}h{minutes % 60:02d}"


def minutes_text(seconds) -> str:
    return "-" if pd.isna(seconds) else f"{round(float(seconds) / 60)} min"


def km_text(metres) -> str:
    if pd.isna(metres):
        return "-"
    km = float(metres) / 1000
    return f"{km:.1f} km" if km < 10 else f"{km:.0f} km"


def tonnes_text(kg) -> str:
    return "-" if pd.isna(kg) else f"{float(kg) / 1000:.1f} t"


def _whole(value) -> str:
    return "-" if pd.isna(value) else f"{float(value):.0f}"


def _metric_text(metric: str, value) -> str:
    if pd.isna(value):
        return "-"
    return duration_text(value) if metric == "sleep_s" else f"{float(value):.0f}"


def _plain(value):
    """A JSON-friendly scalar: None for any kind of null, Python numbers and ISO dates."""
    if value is None or value is pd.NA or (not isinstance(value, str) and pd.isna(value)):
        return None
    if isinstance(value, pd.Timestamp):
        return value.date().isoformat()
    if isinstance(value, np.bool_ | bool):
        return bool(value)
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.floating):
        return float(value)
    return value


def _iso(day) -> str:
    return pd.Timestamp(day).date().isoformat()


# --- what the data is up to ------------------------------------------------------------------


def _last_garmin_date(tables: Tables, today: pd.Timestamp) -> pd.Timestamp | None:
    wellness = tables.get("daily_wellness")
    if wellness is None:
        return None
    columns = [c for c in WELLNESS_VALUE_COLUMNS if c in wellness]
    has_value = wellness[columns].notna().any(axis=1) & (wellness["calendar_date"] <= today)
    dates = wellness.loc[has_value, "calendar_date"]
    return dates.max() if len(dates) else None


def last_food_date(tables: Tables) -> pd.Timestamp | None:
    nutrition = tables.get("daily_nutrition")
    if nutrition is None:
        return None
    logged = nutrition.loc[nutrition["log_status"] != "missing", "date"]
    return logged.max() if len(logged) else None


def _last_of(tables: Tables, name: str, column: str) -> pd.Timestamp | None:
    table = tables.get(name)
    return table[column].max() if table is not None else None


def data_freshness(tables: Tables, today: pd.Timestamp) -> list[dict]:
    """Per source: last date, its age and the command that updates it. Null date: no data yet."""
    sources = (
        ("Garmin", _last_garmin_date(tables, today), FETCH, "not fetched"),
        ("Check-in", _last_of(tables, "journal_morning", "entry_date"), JOURNAL_SYNC, "not synced"),
        (
            "Weight",
            _last_of(tables, "daily_body_weight", "date"),
            IMPORT_MACROFACTOR,
            "no weigh-ins",
        ),
        ("Workouts", _last_of(tables, "mf_workouts", "date"), IMPORT_MACROFACTOR, "not imported"),
        ("Food log", last_food_date(tables), IMPORT_MACROFACTOR, "not imported"),
    )
    rows = []
    for name, last, command, empty in sources:
        if last is None or pd.isna(last):
            rows.append(
                {
                    "source": name,
                    "last_date": None,
                    "age_days": None,
                    "text": empty,
                    "command": command,
                }
            )
            continue
        age = int((today - last).days)
        text = "today" if age == 0 else f"{date_text(last)} ({age_text(age)})"
        rows.append(
            {
                "source": name,
                "last_date": _iso(last),
                "age_days": age,
                "text": text,
                "command": command,
            }
        )
    return rows


# --- check-in first (D48) --------------------------------------------------------------------


def has_check_in(tables: Tables, today: pd.Timestamp) -> bool:
    morning = tables.get("journal_morning")
    return morning is not None and bool((morning["entry_date"] == today).any())


def has_watch_values_today(tables: Tables, today: pd.Timestamp) -> bool:
    wellness = tables.get("daily_wellness")
    if wellness is None:
        return False
    row = wellness[wellness["calendar_date"] == today]
    columns = [c for c in WELLNESS_VALUE_COLUMNS if c in wellness]
    return bool(len(row) and row[columns].notna().any(axis=None))


def watch_hidden(tables: Tables, today: pd.Timestamp, shown_anyway: bool) -> bool:
    """Today's watch values wait for today's check-in, until "Show anyway" (D48). Training totals
    stay visible: only today's scores could anchor the morning rating."""
    if shown_anyway or has_check_in(tables, today):
        return False
    return has_watch_values_today(tables, today)


# --- Today -----------------------------------------------------------------------------------


def _comparison(metric: str, score: float, level, notable: float) -> str:
    if pd.notna(level) and level in FLAGGED:
        return f"{WORSE_DIRECTION[metric]} · {level} ({score:.1f})"
    if score <= -notable:
        return f"better than usual ({score:+.1f})"
    return f"within your usual range ({score:+.1f})"


def _metric_view(row, notable: float) -> dict:
    metric = row["metric"]
    value, score, partial = row["value"], row["score"], bool(row["partial"])
    if pd.isna(value):
        wording = "no data"
    elif partial:
        wording = "day not finished, no score yet"
    elif pd.isna(score):
        wording = "no baseline yet"
    else:
        wording = _comparison(metric, float(score), row["level"], notable)
    return {
        "metric": metric,
        "label": LABELS[metric],
        "value": _plain(value),
        "text": _metric_text(metric, value),
        "usual": _plain(row["baseline_median"]),
        "usual_text": _metric_text(metric, row["baseline_median"]),
        "score": _plain(score),
        "level": _plain(row["level"]),
        "partial": partial,
        "wording": wording,
    }


def _latest_with_value(
    baseline: pd.DataFrame, metrics: tuple[str, ...], on_or_before: pd.Timestamp
) -> pd.Timestamp | None:
    part = baseline[
        baseline["metric"].isin(metrics)
        & baseline["value"].notna()
        & (baseline["date"] <= on_or_before)
    ]
    return part["date"].max() if len(part) else None


def _metrics_on(
    baseline: pd.DataFrame, metrics: tuple[str, ...], day: pd.Timestamp, notable: float
) -> list[dict]:
    rows = baseline[(baseline["date"] == day) & baseline["metric"].isin(metrics)]
    by_metric = {row["metric"]: row for _, row in rows.iterrows()}
    return [_metric_view(by_metric[m], notable) for m in metrics if m in by_metric]


def _night_block(
    baseline: pd.DataFrame, wellness: pd.DataFrame | None, today: pd.Timestamp, notable: float
) -> dict | None:
    day = _latest_with_value(baseline, LAST_NIGHT_METRICS, today)
    if day is None:
        return None
    age = int((today - day).days)
    heading = "Last night, from the watch"
    if age:
        heading = f"The night before {day_text(day)} ({age_text(age)}), from the watch"
    status = None
    if wellness is not None and "hrv_status" in wellness:
        found = wellness.loc[wellness["calendar_date"] == day, "hrv_status"]
        status = _plain(found.iloc[0]) if len(found) else None
    return {
        "date": _iso(day),
        "age_days": age,
        "heading": heading,
        "metrics": _metrics_on(baseline, LAST_NIGHT_METRICS, day, notable),
        "garmin_hrv_status": status,
    }


def _whole_day_block(baseline: pd.DataFrame, today: pd.Timestamp, notable: float) -> dict | None:
    yesterday = today - pd.Timedelta(days=1)
    day = _latest_with_value(baseline, WHOLE_DAY_METRICS, yesterday)
    if day is None:
        return None
    age = int((today - day).days)
    heading = "Yesterday, whole day" if day == yesterday else f"{day_text(day)}, whole day"
    if day != yesterday:
        heading += f" ({age_text(age)})"
    return {
        "date": _iso(day),
        "age_days": age,
        "heading": heading,
        "metrics": _metrics_on(baseline, WHOLE_DAY_METRICS, day, notable),
    }


def _context_views(
    baseline: pd.DataFrame, daily: pd.DataFrame | None, blocks: list[dict | None]
) -> list[dict]:
    """Rates for each flagged metric shown (D42), from the one function `coach recovery` uses."""
    if daily is None:
        return []
    views = []
    for block in blocks:
        if block is None:
            continue
        day = pd.Timestamp(block["date"])
        found = daily[daily["date"] == day]
        if found.empty:
            continue
        row = found.iloc[0].astype("object")
        for metric in block["metrics"]:
            if metric["level"] in FLAGGED:
                views.append(_context_view(metric["metric"], day, row, baseline, daily))
    return views


def _context_view(metric, day, row, baseline, daily) -> dict:
    found = context_rates(metric, row, baseline, daily)
    return {
        "date": _iso(day),
        "metric": metric,
        "label": LABELS[metric],
        "word": found.word,
        "flagged_days": found.flagged_days,
        "too_few_days": found.too_few_days,
        "rates": found.rates[["label", "on_flagged", "on_other"]].to_dict("records"),
        "logged": list(found.logged),
    }


def check_in_view(tables: Tables, today: pd.Timestamp) -> dict | None:
    morning = tables.get("journal_morning")
    if morning is None:
        return None
    rows = morning[morning["entry_date"] == today]
    if rows.empty:
        return None
    row = rows.iloc[-1]
    return {"date": _iso(today), **_answers(row), "crossed": _crossed(tables, today)}


def _answers(row) -> dict:
    limits = []
    illness = row.get("illness")
    if pd.notna(illness) and illness != "none":
        limits.append(f"illness: {ILLNESS_TEXT.get(illness, illness)}")
    for key, label in (("injury_running", "running"), ("injury_strength", "strength")):
        value = row.get(key)
        if pd.notna(value) and value != "none":
            limits.append(f"{label}: {INJURY_TEXT.get(value, value)}")
    scales = (
        ("Recovery", "recovery", 10),
        ("Sleep quality", "sleep_quality", 5),
        ("Fatigue", "fatigue", 5),
        ("Soreness", "soreness", 5),
        ("Life stress", "stress", 5),
    )
    answers = [
        {
            "label": label,
            "value": _plain(row.get(key)),
            "text": "-" if pd.isna(row.get(key)) else f"{int(row.get(key))} / {top}",
        }
        for label, key, top in scales
    ]
    answers.append(
        {
            "label": "Illness / injury",
            "value": None,
            "text": "; ".join(limits) if limits else "none",
        }
    )
    return {"answers": answers}


def _reasons_text(reasons):
    """`sleep_quality 2, stress 4` → `sleep quality 2, life stress 4`; a null stays null."""
    if pd.isna(reasons):
        return None
    return reasons.replace("sleep_quality", "sleep quality").replace("stress", "life stress")


def _crossed(tables: Tables, day: pd.Timestamp) -> str | None:
    daily = tables.get("daily_recovery")
    if daily is None:
        return None
    found = daily.loc[daily["date"] == day, "subjective_reasons"]
    return _reasons_text(found.iloc[0]) if len(found) else None


def _window(daily: pd.DataFrame, end: pd.Timestamp, days: int) -> pd.DataFrame:
    dates = pd.date_range(end - pd.Timedelta(days=days - 1), end, freq="D")
    return daily.set_index("date").reindex(dates)


def _covered(frame: pd.DataFrame, need: int) -> bool:
    return int(frame["observed"].fillna(False).astype(bool).sum()) >= need


def _total(frame: pd.DataFrame, *columns: str) -> float:
    return float(sum(frame[c].sum(min_count=1) for c in columns))


def _sessions_between(sessions, start, end) -> pd.DataFrame | None:
    if sessions is None:
        return None
    return sessions[(sessions["date"] >= start) & (sessions["date"] <= end)]


def _strength_figures(sessions: pd.DataFrame | None) -> dict:
    """Known sets and tonnage, the strength sessions without set data, and the split."""
    if sessions is None:
        return {"sets": 0.0, "without": 0, "tonnage": 0.0, "lower": None, "upper": None}
    strength = sessions[sessions["sport_group"] == "strength"]
    known = strength[strength["mf_working_sets"].notna()]
    split_known = len(known) and known["mf_tonnage_lower_kg"].notna().all()
    return {
        "sets": float(known["mf_working_sets"].sum()),
        "without": len(strength) - len(known),
        "tonnage": float(known["mf_tonnage_kg"].sum()),
        "lower": float(known["mf_tonnage_lower_kg"].sum()) if split_known else None,
        "upper": float(known["mf_tonnage_upper_kg"].sum()) if split_known else None,
    }


def _without_text(count: int) -> str:
    return f"{count} session{'' if count == 1 else 's'} without set data"


def _no_set_data(figures: dict) -> bool:
    """Strength sessions, none with sets: the figures are unknown, not 0 (D46)."""
    return not figures["sets"] and bool(figures["without"])


def _sets_note(figures: dict) -> str | None:
    """Beside the known sets: "14 sets" + "+ 1 session without set data"."""
    if not figures["without"]:
        return None
    text = _without_text(figures["without"])
    return text if _no_set_data(figures) else f"+ {text}"


def _item(key, label, value, text, average=None, average_text=None, compare=None, note=None):
    return {
        "key": key,
        "label": label,
        "value": _plain(value),
        "text": text,
        "average": _plain(average),
        "compare": compare or (f"28-day average {average_text}" if average_text else None),
        "note": note,
    }


def last_7_days(tables: Tables, end: pd.Timestamp) -> list[dict]:
    """The 7 days ending on `end` against the 28-day weekly average (28-day total ÷ 4)."""
    daily = tables.get("daily_load")
    if daily is None:
        return []
    week, month = _window(daily, end, 7), _window(daily, end, 28)
    week_ok, month_ok = _covered(week, WEEK_COVERAGE_DAYS), _covered(month, MONTH_COVERAGE_DAYS)
    sessions = tables.get("session_load")
    week_sessions = _sessions_between(sessions, week.index[0], end)
    month_sessions = _sessions_between(sessions, month.index[0], end)

    def summed(key, label, columns, formatter):
        value = _total(week, *columns) if week_ok else None
        average = _total(month, *columns) / 4 if month_ok else None
        text = formatter(value) if week_ok else "not enough watch days"
        average_text = formatter(average) if month_ok else None
        return _item(key, label, value, text, average, average_text)

    items = [
        summed("load", "Load (TRIMP)", ["total_trimp"], _whole),
        summed(
            "time_on_feet",
            "Time on feet",
            ["run_all_duration_s", "walk_hike_duration_s"],
            duration_text,
        ),
        summed("time_ran", "Time ran", ["run_all_duration_s"], duration_text),
        summed("distance", "Running distance", ["run_all_distance_m"], km_text),
        summed("climb", "Running climb", ["run_all_elevation_gain_m"], lambda v: f"{_whole(v)} m"),
    ]
    treadmill = 0
    if week_sessions is not None:
        treadmill = int((week_sessions["activity_type"] == "treadmill_running").sum())
    if treadmill and week_ok:
        items[-1]["note"] = (
            f"{treadmill} treadmill run{'' if treadmill == 1 else 's'} without climb"
        )

    longest = week["run_all_longest_s"].max() if week_ok else None
    longest_month = month["run_all_longest_s"].max() if month_ok else None
    items.append(
        _item(
            "longest_run",
            "Longest run",
            longest,
            minutes_text(longest) if week_ok else "not enough watch days",
            longest_month,
            compare=f"28-day longest {minutes_text(longest_month)}" if month_ok else None,
        )
    )

    if sessions is not None:
        now, then = _strength_figures(week_sessions), _strength_figures(month_sessions)
        lower_bound = "at least " if then["without"] else ""
        unknown = _no_set_data(now)
        sets_text = "no set data" if unknown else f"{now['sets']:g} sets"
        tonnage_text = "no set data" if unknown else tonnes_text(now["tonnage"])
        split = None
        if now["lower"] is not None and not unknown:
            split = f"lower {tonnes_text(now['lower'])}, upper {tonnes_text(now['upper'])}"
        items.append(
            _item(
                "sets",
                "Strength",
                now["sets"] if week_ok and not unknown else None,
                sets_text if week_ok else "not enough watch days",
                then["sets"] / 4 if month_ok else None,
                compare=f"28-day average {lower_bound}{then['sets'] / 4:.0f} sets"
                if month_ok
                else None,
                note=_sets_note(now) if week_ok else None,
            )
        )
        items.append(
            _item(
                "tonnage",
                "Tonnage",
                now["tonnage"] if week_ok and not unknown else None,
                tonnage_text if week_ok else "not enough watch days",
                then["tonnage"] / 4 if month_ok else None,
                compare=f"28-day average {lower_bound}{tonnes_text(then['tonnage'] / 4)}"
                if month_ok
                else None,
                note=split if week_ok else None,
            )
        )
    return items


def _is_micro(row) -> bool:
    value = row.get("micro_session") if hasattr(row, "get") else None
    return bool(value) if value is not None and not pd.isna(value) else False


def _session_view(row) -> dict:
    sport = SPORT_LABELS.get(row["sport_group"], row["sport_group"])
    return {
        "sport": MICRO_LABEL if _is_micro(row) else sport,
        "duration_text": duration_text(row["duration_s"]),
        "distance_text": km_text(row["distance_m"]) if row["distance_m"] else None,
        "climb_text": f"{_whole(row['elevation_gain_m'])} m" if row["elevation_gain_m"] else None,
        "trimp_text": _whole(row["trimp"]),
        "session_rpe": _plain(row["srpe"]),
    }


def _cleaned(row):
    """Null distance and climb read the same as 0: a strength session has neither."""
    out = row.copy()
    for column in ("distance_m", "elevation_gain_m"):
        if pd.isna(out[column]):
            out[column] = 0.0
    return out


def today_view(tables: Tables, today: pd.Timestamp, config: RecoveryConfig) -> dict:
    """Everything on the Today page, as plain data (no pandas objects)."""
    today = pd.Timestamp(today).normalize()
    yesterday = today - pd.Timedelta(days=1)
    baseline = tables.get("recovery_baseline")
    daily = tables.get("daily_recovery")
    wellness = tables.get("daily_wellness")
    night = whole_day = None
    unfinished: list[dict] = []
    context: list[dict] = []
    if baseline is not None:
        night = _night_block(baseline, wellness, today, config.notable)
        whole_day = _whole_day_block(baseline, today, config.notable)
        rows = _metrics_on(baseline, UNFINISHED_METRICS, today, config.notable)
        unfinished = [m for m in rows if m["value"] is not None]
        context = _context_views(baseline, daily, [night, whole_day])

    load = tables.get("daily_load")
    window_end = yesterday
    if load is not None:
        window_end = min(yesterday, load["date"].max())
    age = int((today - window_end).days)
    window_heading = "Last 7 full days, against your 28-day weekly average"
    if window_end != yesterday:
        window_heading = (
            f"7 days up to {day_text(window_end)} ({age_text(age)}), "
            "against the 28-day weekly average"
        )

    return {
        "today": _iso(today),
        "today_text": day_text(today),
        "freshness": data_freshness(tables, today),
        "check_in": check_in_view(tables, today),
        "night": night,
        "whole_day": whole_day,
        "unfinished": unfinished,
        "context": context,
        "window": {
            "end": _iso(window_end),
            "stale": window_end != yesterday,
            "heading": window_heading,
            "items": last_7_days(tables, window_end),
        },
        "today_sessions": sessions_on(tables, today),
    }


def sessions_on(tables: Tables, day: pd.Timestamp) -> list[dict]:
    """The sessions of one date, as plain data."""
    sessions = tables.get("session_load")
    if sessions is None:
        return []
    return [_session_view(_cleaned(row)) for _, row in sessions[sessions["date"] == day].iterrows()]


# --- the phone (M8b) -------------------------------------------------------------------------

FAMILY_LABELS = {
    "autonomic_level": "HRV and resting HR",
    "sleep_level": "Sleep",
    "stress_level": "Stress",
    "subjective_level": "Check-in",
}
# The sets come from MacroFactor's export, or from the switch from the app's log (D103).
NO_SET_DATA_NOTE = (
    "Sets and tonnage appear once this session's sets are in the app's log or a MacroFactor export."
)


def day_sessions(tables: Tables, day: pd.Timestamp) -> dict | None:
    """One date's sessions with that day's load and time on feet; None without a session.

    Load sums the sessions with TRIMP and is null if none has (C7); the count without TRIMP is
    kept beside it. A strength session without sets gets a note, never a 0 (D46)."""
    sessions = tables.get("session_load")
    if sessions is None:
        return None
    day = pd.Timestamp(day).normalize()
    part = sessions[sessions["date"] == day]
    if part.empty:
        return None
    load = part["trimp"].sum(min_count=1)
    feet = part[part["sport_group"].isin((*RUN_ALL_MEMBERS, "walk_hike"))]
    strength = part[part["sport_group"] == "strength"]
    without_sets = int(strength["mf_working_sets"].isna().sum())
    # A micro-session's load is an estimate from the log (D109): never a session without TRIMP.
    micro = (
        part["micro_session"].astype("boolean").fillna(False).to_numpy(dtype=bool)
        if "micro_session" in part
        else np.zeros(len(part), dtype=bool)
    )
    return {
        "date": _iso(day),
        "sessions": sessions_on(tables, day),
        "load": _plain(load),
        "load_text": _whole(load),
        "without_trimp": int(part["trimp"].isna().to_numpy()[~micro].sum()),
        "time_on_feet_text": duration_text(feet["duration_s"].sum()) if len(feet) else None,
        "note": NO_SET_DATA_NOTE if without_sets else None,
    }


def _day_metric(row, notable: float) -> dict:
    metric = row["metric"]
    sustained = row["sustained"]
    return {
        **_metric_view(row, notable),
        "trend_text": _metric_text(metric, row["trend_7d"]),
        "trend_score": _plain(row["trend_score"]),
        "sustained": bool(sustained) if pd.notna(sustained) else False,
    }


def recent_days(
    tables: Tables, end: pd.Timestamp, config: RecoveryConfig, days: int = 14
) -> list[dict]:
    """The days up to `end` that have data, newest first: each metric's value, usual, score,
    level and 7-day trend, and the family levels (D52). The same rows as `coach recovery`."""
    baseline = tables.get("recovery_baseline")
    if baseline is None:
        return []
    daily = tables.get("daily_recovery")
    families = daily.set_index("date") if daily is not None else pd.DataFrame()
    end = min(pd.Timestamp(end).normalize(), baseline["date"].max())
    dates = pd.date_range(end=end, periods=days, freq="D")[::-1]
    part = baseline[baseline["date"].isin(dates)]
    rows = {(row["date"], row["metric"]): row for _, row in part.iterrows()}
    out = []
    for day in dates:
        metrics = [
            _day_metric(rows[(day, metric)], config.notable)
            for metric in METRIC_ORDER
            if (day, metric) in rows
        ]
        levels = []
        if day in families.index:
            found = families.loc[day]
            for column, label in FAMILY_LABELS.items():
                if column in found and pd.notna(found[column]):
                    levels.append({"label": label, "level": found[column]})
        out.append({"date": _iso(day), "metrics": metrics, "families": levels})
    return out


# --- weeks -----------------------------------------------------------------------------------


def monday_of(dates):
    """The Monday starting the week of each date (a Series or one Timestamp)."""
    if isinstance(dates, pd.Series):
        return (dates - pd.to_timedelta(dates.dt.day_of_week, unit="D")).dt.normalize()
    day = pd.Timestamp(dates).normalize()
    return day - pd.Timedelta(days=day.weekday())


def _foot_kind(row_type: pd.Series) -> pd.Series:
    return row_type.map(lambda t: "hiking_h" if t == "hiking" else "walking_h")


def weekly_summary(tables: Tables, today: pd.Timestamp) -> pd.DataFrame | None:
    """One row per Monday-to-Sunday week, oldest first, including weeks with nothing observed.

    `status`: `full` (≥ 6 of 7 days observed), `no_data` (fewer: every figure null, not 0) or
    `so_far` (the week still running: figures up to today, not comparable with a full week)."""
    daily = tables.get("daily_load")
    if daily is None:
        return None
    today = pd.Timestamp(today).normalize()
    days = daily[daily["date"] <= today].copy()
    if days.empty:
        return None
    days["start"] = monday_of(days["date"])
    current = monday_of(today)
    weeks = pd.date_range(days["start"].min(), current, freq="7D")
    by_week = days.groupby("start")
    out = pd.DataFrame({"start": weeks}).set_index("start")
    observed = days["observed"].fillna(False).astype(bool).groupby(days["start"]).sum()
    out["observed_days"] = observed.reindex(weeks, fill_value=0).astype("int64")
    out["status"] = np.where(out["observed_days"] >= WEEK_COVERAGE_DAYS, "full", "no_data")
    out.loc[out.index == current, "status"] = "so_far"

    def summed(column: str, factor: float = 1.0) -> pd.Series:
        return by_week[column].sum(min_count=1).reindex(weeks) * factor

    out["load"] = summed("total_trimp")
    for group in GROUPS:
        out[f"trimp_{group}"] = summed(f"{group}_trimp")
    out["sessions_without_trimp"] = summed("sessions_without_trimp")
    if "micro_load_estimate" in days:
        out["micro_load"] = summed("micro_load_estimate")
        out["micro_sessions"] = summed("micro_sessions")
    else:
        out["micro_load"] = out["micro_sessions"] = np.nan
    out["time_ran_h"] = summed("run_all_duration_s", 1 / 3600)
    out["walk_hike_h"] = summed("walk_hike_duration_s", 1 / 3600)
    out["time_on_feet_h"] = out["time_ran_h"] + out["walk_hike_h"]
    out["distance_km"] = summed("run_all_distance_m", 1 / 1000)
    out["climb_m"] = summed("run_all_elevation_gain_m")
    out["longest_min"] = by_week["run_all_longest_s"].max().reindex(weeks) / 60
    out = out.join(_weekly_from_sessions(tables.get("session_load"), weeks, today))
    # Unknown, not 0: no figure at all for a past week below the coverage rule.
    figures = [c for c in out.columns if c not in ("observed_days", "status")]
    out.loc[out["status"] == "no_data", figures] = np.nan
    out = out.reset_index()
    out["end"] = out["start"] + pd.Timedelta(days=7)
    out["so_far"] = out["status"] == "so_far"
    return out


SESSION_WEEK_COLUMNS = (
    "hiking_h",
    "walking_h",
    "treadmill_runs",
    *ZONES.values(),
    "sets",
    "sessions_without_sets",
    "strength_sessions",
    "tonnage_kg",
    *TONNAGE_PARTS.values(),
    "micro_minutes",
    "micro_sets",
)


def _weekly_from_sessions(
    sessions: pd.DataFrame | None, weeks: pd.DatetimeIndex, today: pd.Timestamp
) -> pd.DataFrame:
    out = pd.DataFrame(0.0, index=weeks, columns=list(SESSION_WEEK_COLUMNS))
    out.index.name = "start"
    out[list(TONNAGE_PARTS.values())] = np.nan
    if sessions is None:
        return out
    part = sessions[sessions["date"] <= today].copy()
    part["start"] = monday_of(part["date"])
    feet = part[part["sport_group"] == "walk_hike"]
    if len(feet):
        hours = (
            feet.groupby(["start", _foot_kind(feet["activity_type"])])["duration_s"].sum() / 3600
        )
        for kind, values in hours.groupby(level=1):
            out[kind] = values.droplevel(1).reindex(weeks, fill_value=0.0)
    runs = part[part["sport_group"].isin(RUN_ALL_MEMBERS)]
    treadmill = runs[runs["activity_type"] == "treadmill_running"].groupby("start").size()
    out["treadmill_runs"] = treadmill.reindex(weeks, fill_value=0).astype("float64")
    for column in ZONES.values():
        out[column] = runs.groupby("start")[column].sum().reindex(weeks, fill_value=0.0) / 60

    strength = part[part["sport_group"] == "strength"]
    micro = (
        strength["micro_session"].astype("boolean").fillna(False).astype(bool)
        if "micro_session" in strength
        else pd.Series(False, index=strength.index)
    )
    small = strength[micro]
    out["micro_minutes"] = (
        small.groupby("start")["duration_s"].sum().reindex(weeks, fill_value=0.0) / 60
    )
    out["micro_sets"] = (
        small.groupby("start")["mf_working_sets"].sum().reindex(weeks, fill_value=0.0)
    )
    # Micro-sessions are counted on their own (D109); their sets count in the week's volume.
    main = strength[~micro]
    known = strength[strength["mf_working_sets"].notna()]
    counts = main.groupby("start").size().reindex(weeks, fill_value=0)
    known_counts = main[main["mf_working_sets"].notna()].groupby("start").size()
    known_counts = known_counts.reindex(weeks, fill_value=0)
    out["strength_sessions"] = counts.astype("float64")
    out["sessions_without_sets"] = (counts - known_counts).astype("float64")
    # Known sets are shown beside the count without data. With none known they are unknown.
    no_known = (counts > 0) & (known_counts == 0)
    sets = known.groupby("start")["mf_working_sets"].sum().reindex(weeks, fill_value=0.0)
    tonnage = known.groupby("start")["mf_tonnage_kg"].sum().reindex(weeks, fill_value=0.0)
    out["sets"] = sets.mask(no_known)
    out["tonnage_kg"] = tonnage.mask(no_known)
    if len(known) and known["mf_tonnage_lower_kg"].notna().any():
        for column in TONNAGE_PARTS.values():
            values = known.groupby("start")[column].sum().reindex(weeks, fill_value=0.0)
            out[column] = values.mask(no_known)
    return out


def _era_starts(tables: Tables) -> pd.Series:
    """The first date of each run of one device, oldest first; empty if eras are unknown."""
    daily = tables.get("daily_recovery")
    if daily is None:
        return pd.Series(dtype="datetime64[us]")
    known = daily.dropna(subset=["device_era"]).sort_values("date")
    eras = known["device_era"].astype("object").to_numpy()
    first_of_run = np.r_[True, eras[1:] != eras[:-1]][: len(eras)]
    return known.loc[first_of_run, "date"].reset_index(drop=True)


def current_watch_start(tables: Tables) -> pd.Timestamp | None:
    """The first date of the newest device era (D37), or None if eras are unknown."""
    starts = _era_starts(tables)
    return starts.iloc[-1] if len(starts) else None


def device_switches(tables: Tables, start: pd.Timestamp, end: pd.Timestamp) -> list[pd.Timestamp]:
    """Dates in the range where the watch changed: the baselines restart there (D37)."""
    dates = _era_starts(tables).iloc[1:]
    return list(dates[(dates >= start) & (dates <= end)])


def weeks_in_range(
    weekly: pd.DataFrame, preset: str, watch_start: pd.Timestamp | None
) -> pd.DataFrame:
    count = TRAINING_RANGES.get(preset) or NUTRITION_RANGES.get(preset)
    if count:
        return weekly.tail(count).reset_index(drop=True)
    if preset == "This watch" and watch_start is not None:
        return weekly[weekly["end"] > watch_start].reset_index(drop=True)
    return weekly.reset_index(drop=True)


def days_range(
    preset: str, today: pd.Timestamp, watch_start: pd.Timestamp | None, first: pd.Timestamp
) -> tuple[pd.Timestamp, pd.Timestamp]:
    """(first date, last date) of a Recovery preset."""
    count = RECOVERY_RANGES.get(preset)
    if count:
        return today - pd.Timedelta(days=count - 1), today
    if preset == "This watch" and watch_start is not None:
        return watch_start, today
    return first, today


def weekly_load_long(weekly: pd.DataFrame) -> pd.DataFrame:
    """Weekly TRIMP in 6 folded groups: one row per week and group with a value."""
    rows = []
    for order, (name, groups) in enumerate(FOLDED_GROUPS.items()):
        columns = [f"trimp_{g}" for g in groups]
        rows.append(
            weekly[["start", "end", "so_far", "sessions_without_trimp"]].assign(
                group=name,
                order=order,
                trimp=weekly[columns].sum(axis=1, min_count=1),
            )
        )
    if "micro_load" in weekly and (weekly["micro_load"].fillna(0) > 0).any():
        rows.append(
            weekly[["start", "end", "so_far", "sessions_without_trimp"]].assign(
                group=MICRO_GROUP, order=len(FOLDED_GROUPS), trimp=weekly["micro_load"]
            )
        )
    long = pd.concat(rows, ignore_index=True)
    return long[long["trimp"].notna()].reset_index(drop=True)


def weekly_load_table(weekly: pd.DataFrame) -> pd.DataFrame:
    """All 8 groups, one row per week; the micro-sessions' estimate on its own (D109)."""
    table = pd.DataFrame({"Week of": weekly["start"].dt.date, "Status": _status_text(weekly)})
    table["Total"] = weekly["load"].round(0)
    for group in GROUPS:
        table[SPORT_LABELS[group]] = weekly[f"trimp_{group}"].round(0)
    table["Sessions without TRIMP"] = weekly["sessions_without_trimp"]
    if "micro_load" in weekly:
        table[MICRO_GROUP] = weekly["micro_load"].round(1)
    return table


def _status_text(weekly: pd.DataFrame) -> pd.Series:
    return weekly["status"].map({"full": "", "no_data": "no data", "so_far": "so far"})


def time_on_feet_long(weekly: pd.DataFrame) -> pd.DataFrame:
    columns = dict(zip(FEET_KINDS, ("time_ran_h", "hiking_h", "walking_h"), strict=True))
    rows = [
        weekly[["start", "end", "so_far"]].assign(kind=kind, order=order, hours=weekly[column])
        for order, (kind, column) in enumerate(columns.items())
    ]
    long = pd.concat(rows, ignore_index=True)
    return long[long["hours"].notna()].reset_index(drop=True)


def zones_long(weekly: pd.DataFrame) -> pd.DataFrame:
    rows = [
        weekly[["start", "end", "so_far"]].assign(zone=zone, order=order, minutes=weekly[column])
        for order, (zone, column) in enumerate(ZONES.items())
    ]
    long = pd.concat(rows, ignore_index=True)
    return long[long["minutes"].fillna(0) > 0].reset_index(drop=True)


def tonnage_long(weekly: pd.DataFrame) -> pd.DataFrame:
    rows = [
        weekly[["start", "end", "so_far", "sessions_without_sets"]].assign(
            region=region, order=order, kg=weekly[column]
        )
        for order, (region, column) in enumerate(TONNAGE_PARTS.items())
    ]
    long = pd.concat(rows, ignore_index=True)
    return long[long["kg"].notna()].reset_index(drop=True)


def load_trend(tables: Tables, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame | None:
    """7-day load and the 28-day weekly average per date; one row per date, null where unknown."""
    daily = tables.get("daily_load")
    if daily is None:
        return None
    dates = pd.date_range(start, end, freq="D")
    part = daily.set_index("date").reindex(dates)
    return pd.DataFrame(
        {
            "date": dates,
            "Last 7 days": part["total_trimp_7d"].to_numpy(),
            "Weekly average over 28 days": (part["total_trimp_28d"] / 4).to_numpy(),
        }
    )


def flag_spans(tables: Tables, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    """Logged injury or illness as date spans (`start`, `end` exclusive, `note`), clipped to the
    range. Nothing logged gives no span: that means not known, never healthy (D36)."""
    empty = pd.DataFrame(columns=["start", "end", "note"]).astype(
        {"start": "datetime64[us]", "end": "datetime64[us]", "note": "object"}
    )
    flags = tables.get("daily_flags")
    if flags is None:
        return empty
    part = flags[(flags["date"] >= start) & (flags["date"] <= end)].sort_values("date")
    notes = part.apply(_flag_note, axis=1) if len(part) else pd.Series(dtype="object")
    spans = []
    current = None
    for day, note in zip(part["date"], notes, strict=True):
        if (
            note
            and current
            and current["note"] == note
            and current["last"] == day - pd.Timedelta(days=1)
        ):
            current["last"] = day
        elif note:
            current = {"start": day, "last": day, "note": note}
            spans.append(current)
        else:
            current = None
    if not spans:
        return empty
    out = pd.DataFrame(spans)
    out["end"] = out["last"] + pd.Timedelta(days=1)
    return out[["start", "end", "note"]]


def _flag_note(row) -> str:
    parts = []
    running, strength = row["injury_running"], row["injury_strength"]
    if pd.notna(running) and running in LOGGED_INJURY:
        parts.append(f"injury: {running} running")
    if pd.notna(strength) and strength in LOGGED_INJURY:
        parts.append(f"injury: {strength} strength")
    illness = row["illness"]
    if pd.notna(illness) and illness != "none":
        parts.append(f"illness: {ILLNESS_TEXT.get(illness, illness)}")
    return "; ".join(parts)


def weekly_running_table(weekly: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Week of": weekly["start"].dt.date,
            "Status": _status_text(weekly),
            "Time ran (h)": weekly["time_ran_h"].round(2),
            "Hiking (h)": weekly["hiking_h"].round(2),
            "Walking (h)": weekly["walking_h"].round(2),
            "Time on feet (h)": weekly["time_on_feet_h"].round(2),
            "Distance (km)": weekly["distance_km"].round(1),
            "Climb (m)": weekly["climb_m"].round(0),
            "Treadmill runs without climb": weekly["treadmill_runs"],
            "Longest run (min)": weekly["longest_min"].round(0),
        }
    )


def weekly_zones_table(weekly: pd.DataFrame) -> pd.DataFrame:
    table = pd.DataFrame({"Week of": weekly["start"].dt.date, "Status": _status_text(weekly)})
    for zone, column in ZONES.items():
        table[f"{zone} (min)"] = weekly[column].round(0)
    return table


def weekly_strength_table(weekly: pd.DataFrame) -> pd.DataFrame:
    table = pd.DataFrame(
        {
            "Week of": weekly["start"].dt.date,
            "Status": _status_text(weekly),
            "Sessions": weekly["strength_sessions"],
            "Working sets": weekly["sets"],
            "Sessions without set data": weekly["sessions_without_sets"],
            "Tonnage (kg)": weekly["tonnage_kg"].round(0),
        }
    )
    for region, column in TONNAGE_PARTS.items():
        table[f"{region} (kg)"] = weekly[column].round(0)
    # D109: the office micro-sessions on their own; their sets are in the working sets above.
    if "micro_sessions" in weekly:
        table["Micro-sessions"] = weekly["micro_sessions"]
        table["Micro minutes"] = weekly["micro_minutes"].round(0)
        table["Micro working sets"] = weekly["micro_sets"]
    return table


def session_table(
    tables: Tables, start: pd.Timestamp, end: pd.Timestamp, sport: str | None = None
) -> pd.DataFrame | None:
    """Sessions in a date range, newest first; `sport` is a label from SPORT_LABELS."""
    sessions = tables.get("session_load")
    if sessions is None:
        return None
    part = sessions[(sessions["date"] >= start) & (sessions["date"] <= end)]
    if sport:
        groups = [g for g, label in SPORT_LABELS.items() if label == sport]
        part = part[part["sport_group"].isin(groups)]
    part = part.sort_values(["date", "start_utc"], ascending=False, na_position="last")
    sport = part["sport_group"].map(SPORT_LABELS)
    if "micro_session" in part:
        micro = part["micro_session"].astype("boolean").fillna(False).to_numpy(dtype=bool)
        sport = sport.where(~micro, MICRO_LABEL)
    return pd.DataFrame(
        {
            "Date": part["date"].dt.date,
            "Sport": sport,
            "Type": part["activity_type"],
            "Duration": part["duration_s"].map(duration_text),
            "Distance (km)": (part["distance_m"] / 1000).round(1),
            "Climb (m)": part["elevation_gain_m"].round(0),
            "TRIMP": part["trimp"].round(0),
            "Load estimate": part["load_estimate"].round(1)
            if "load_estimate" in part
            else pd.Series(np.nan, index=part.index),
            "Session RPE": part["srpe"].astype("Float64"),
            "RPE from": part["srpe_source"],
            "Garmin's load": part["garmin_training_load"].round(0),
            "Sets": part["mf_working_sets"],
            "Tonnage (kg)": part["mf_tonnage_kg"].round(0),
        }
    )


def sports_present(tables: Tables) -> list[str]:
    sessions = tables.get("session_load")
    if sessions is None:
        return []
    present = set(sessions["sport_group"].dropna())
    return [SPORT_LABELS[g] for g in GROUPS if g in present]


def muscle_sets_table(tables: Tables) -> tuple[pd.DataFrame | None, pd.Timestamp | None]:
    """Sets per muscle per week, for the 12 weeks up to the export's last date, and that date.

    A week with sets for other muscles has a real 0 here. A week with no row at all has blank
    cells: a session MacroFactor never saw may have happened then."""
    long = tables.get("mf_muscle_sets")
    if long is None:
        return None, None
    last = long["date"].max()
    weeks = pd.date_range(end=monday_of(last), periods=MUSCLE_TABLE_WEEKS, freq="7D")
    part = long.assign(week=monday_of(long["date"]))
    part = part[part["week"].isin(weeks)]
    wide = part.pivot_table(index="muscle", columns="week", values="sets", aggfunc="sum")
    wide = wide.reindex(columns=weeks)
    logged_weeks = part["week"].unique()
    wide[list(logged_weeks)] = wide[list(logged_weeks)].fillna(0.0)
    order = [m for muscles in MUSCLES_BY_REGION.values() for m in muscles]
    known = [m for m in order if m in wide.index]
    extra = [m for m in wide.index if m not in order]
    wide = wide.reindex([*known, *extra])
    wide.columns = [date_text(week) for week in wide.columns]
    return wide.rename_axis(index="Muscle", columns=None).reset_index(), last


# --- Recovery --------------------------------------------------------------------------------


def recovery_panel(
    tables: Tables, metric: str, start: pd.Timestamp, end: pd.Timestamp
) -> pd.DataFrame | None:
    """One row per date in the range, null where missing, so a line breaks instead of bridging.

    A partial day's value is left out: it is text on the Today page, not a point (D41, D46)."""
    baseline = tables.get("recovery_baseline")
    if baseline is None:
        return None
    dates = pd.date_range(start, end, freq="D")
    part = baseline[baseline["metric"] == metric].set_index("date").reindex(dates)
    factor = 1 / 3600 if metric == "sleep_s" else 1.0
    value = part["value"].astype("float64").where(~part["partial"].fillna(False).astype(bool))
    usual = part["baseline_median"].astype("float64")
    spread = part["baseline_spread"].astype("float64")
    frame = pd.DataFrame(
        {
            "date": dates,
            "value": (value * factor).to_numpy(),
            "usual": (usual * factor).to_numpy(),
            "low": ((usual - spread) * factor).to_numpy(),
            "high": ((usual + spread) * factor).to_numpy(),
            "trend": (part["trend_7d"].astype("float64") * factor).to_numpy(),
            "score": part["score"].astype("float64").where(value.notna()).to_numpy(),
            "level": part["level"].astype("object").where(value.notna()).to_numpy(),
        }
    )
    frame["level"] = frame["level"].where(frame["level"].isin(FLAGGED), None)
    return frame


def recent_days_table(tables: Tables, end: pd.Timestamp, days: int = 14) -> pd.DataFrame | None:
    """Recent days, newest first: values with their levels, families and sustained trends."""
    baseline = tables.get("recovery_baseline")
    daily = tables.get("daily_recovery")
    if baseline is None or daily is None:
        return None
    dates = pd.date_range(end=end, periods=days, freq="D")[::-1]
    table = pd.DataFrame({"Date": dates.date})
    for metric in METRIC_ORDER:
        part = baseline[baseline["metric"] == metric].set_index("date").reindex(dates)
        table[LABELS[metric]] = [_day_cell(metric, row) for _, row in part.iterrows()]
    family = daily.set_index("date").reindex(dates)
    table["HRV and resting HR"] = family["autonomic_level"].fillna("-").to_numpy()
    table["Sleep level"] = family["sleep_level"].fillna("-").to_numpy()
    table["Stress level"] = family["stress_level"].fillna("-").to_numpy()
    table["Check-in"] = family["subjective_level"].fillna("-").to_numpy()
    sustained = baseline[baseline["sustained"].fillna(False).astype(bool)]
    names = sustained.groupby("date")["metric"].agg(
        lambda metrics: ", ".join(LABELS[m] for m in metrics)
    )
    table["Sustained 7-day trend"] = names.reindex(dates).fillna("-").to_numpy()
    return table


def _day_cell(metric: str, row) -> str:
    if pd.isna(row["value"]):
        return "-"
    text = _metric_text(metric, row["value"])
    if bool(row["partial"]) if pd.notna(row["partial"]) else False:
        return f"{text} *"
    level = row["level"]
    return f"{text} {level}" if pd.notna(level) and level in FLAGGED else text


def flagged_context(tables: Tables, end: pd.Timestamp, days: int = 7) -> list[dict]:
    """Context with rates (D42) for each flagged metric in the days up to `end`, newest first."""
    baseline = tables.get("recovery_baseline")
    daily = tables.get("daily_recovery")
    if baseline is None or daily is None:
        return []
    start = end - pd.Timedelta(days=days - 1)
    part = baseline[
        (baseline["date"] >= start) & (baseline["date"] <= end) & baseline["level"].isin(FLAGGED)
    ].sort_values(["date", "metric"], ascending=[False, True])
    views = []
    for row in part.itertuples():
        found = daily[daily["date"] == row.date]
        if found.empty:
            continue
        day = found.iloc[0].astype("object")
        views.append(_context_view(row.metric, row.date, day, baseline, daily))
    return views


# --- Check-ins -------------------------------------------------------------------------------


def check_in_table(
    tables: Tables, end: pd.Timestamp, days: int | None = None
) -> pd.DataFrame | None:
    """Answers beside the watch's families, side by side and not reconciled (D43)."""
    morning = tables.get("journal_morning")
    if morning is None:
        return None
    part = morning[morning["entry_date"] <= end].sort_values("entry_date", ascending=False)
    if days:
        part = part[part["entry_date"] > end - pd.Timedelta(days=days)]
    daily = tables.get("daily_recovery")
    family = daily.set_index("date") if daily is not None else pd.DataFrame()

    def watch(column: str) -> pd.Series:
        if column not in family:
            return pd.Series(pd.NA, index=part["entry_date"], dtype="object")
        return family[column].reindex(part["entry_date"]).astype("object")

    def level(column: str) -> list[str]:
        return ["-" if pd.isna(value) else value for value in watch(column)]

    return pd.DataFrame(
        {
            "Date": part["entry_date"].dt.date,
            "Recovery": part["recovery"].astype("Float64"),
            "Sleep quality": part["sleep_quality"].astype("Float64"),
            "Fatigue": part["fatigue"].astype("Float64"),
            "Soreness": part["soreness"].astype("Float64"),
            "Life stress": part["stress"].astype("Float64"),
            "Cut-offs crossed": [_reasons_text(r) or "-" for r in watch("subjective_reasons")],
            "Watch: HRV and resting HR": level("autonomic_level"),
            "Watch: sleep": level("sleep_level"),
            "Watch: stress": level("stress_level"),
            "Saw Garmin first": part["saw_garmin_first"],
        }
    )


def check_in_notes(tables: Tables, end: pd.Timestamp) -> pd.DataFrame | None:
    morning = tables.get("journal_morning")
    if morning is None:
        return None
    part = morning[morning["entry_date"] <= end].sort_values("entry_date", ascending=False)
    has_note = part["notes"].notna() | part["pain_location"].notna()
    part = part[has_note]
    return pd.DataFrame(
        {
            "Date": part["entry_date"].dt.date,
            "Pain location": part["pain_location"],
            "Notes": part["notes"],
        }
    )


def session_entries_table(tables: Tables, end: pd.Timestamp) -> pd.DataFrame | None:
    entries = tables.get("journal_sessions")
    if entries is None:
        return None
    part = entries[entries["entry_date"] <= end].sort_values("entry_date", ascending=False)
    sessions = tables.get("session_load")
    matched: set = set()
    if sessions is not None:
        matched = set(sessions["journal_entry_id"].dropna())
    return pd.DataFrame(
        {
            "Date": part["entry_date"].dt.date,
            "Sport": part["sport"].str.replace("_", " ").str.capitalize(),
            "Session RPE": part["session_rpe"].astype("Float64"),
            "Performance": part["performance"].astype("Float64"),
            "Matched to a session": part["entry_id"].map(lambda e: "yes" if e in matched else "no"),
            "Notes": part["notes"],
        }
    )


def entry_counts(tables: Tables) -> dict:
    morning = tables.get("journal_morning")
    entries = tables.get("journal_sessions")
    count = 0 if morning is None else len(morning)
    return {
        "check_ins": count,
        "session_entries": 0 if entries is None else len(entries),
        "milestones": [{"needed": need, "reached": count >= need} for need in JOURNAL_MILESTONES],
    }


# --- Nutrition and weight --------------------------------------------------------------------


def _daily_series(nutrition: pd.DataFrame, column: str, usable: pd.Series) -> pd.Series:
    """A value per calendar date over the log's span, null on days that do not count."""
    series = pd.Series(
        nutrition[column].astype("float64").where(usable).to_numpy(),
        index=pd.DatetimeIndex(nutrition["date"]),
    )
    return series.reindex(pd.date_range(series.index.min(), series.index.max(), freq="D"))


def _usable(nutrition: pd.DataFrame) -> pd.Series:
    return nutrition["log_status"].isin(USABLE_STATUSES)


def calorie_trends(nutrition: pd.DataFrame) -> pd.DataFrame:
    """Trailing means over complete and fasting days (D49), with MacroFactor's estimate (D51).
    One row per date; the means are null below their minimum days, so the line breaks."""
    usable = _usable(nutrition)
    kcal = _daily_series(nutrition, "calories_kcal", usable)
    estimate = pd.Series(
        nutrition["expenditure_kcal"].astype("float64").to_numpy(),
        index=pd.DatetimeIndex(nutrition["date"]),
    ).reindex(kcal.index)
    return pd.DataFrame(
        {
            "date": kcal.index,
            "7-day average": kcal.rolling(CALORIES_SHORT_DAYS, min_periods=CALORIES_SHORT_MIN)
            .mean()
            .to_numpy(),
            "28-day average": kcal.rolling(CALORIES_LONG_DAYS, min_periods=CALORIES_LONG_MIN)
            .mean()
            .to_numpy(),
            "MacroFactor's estimated TDEE": estimate.to_numpy(),
        }
    )


def energy_balance_weeks(nutrition: pd.DataFrame) -> pd.DataFrame:
    """Intake minus MacroFactor's estimate, per week, averaged per usable logged day (D51).

    Only days with both figures; a week needs ≥ 5 of them, otherwise it has no bar. One row per
    week. Days past the last logged day never have a row in `daily_nutrition`."""
    both = nutrition[_usable(nutrition) & nutrition["expenditure_kcal"].notna()].copy()
    weeks = pd.date_range(
        monday_of(nutrition["date"].min()), monday_of(nutrition["date"].max()), freq="7D"
    )
    both["start"] = monday_of(both["date"])
    both["gap"] = both["calories_kcal"].astype("float64") - both["expenditure_kcal"].astype(
        "float64"
    )
    grouped = both.groupby("start")["gap"]
    out = pd.DataFrame({"start": weeks})
    out["end"] = out["start"] + pd.Timedelta(days=7)
    out["days"] = grouped.count().reindex(weeks, fill_value=0).to_numpy()
    average = grouped.mean().reindex(weeks).to_numpy()
    out["average"] = np.where(out["days"] >= ENERGY_WEEK_MIN_DAYS, average, np.nan)
    out["side"] = np.select(
        [out["average"] >= 0, out["average"] < 0],
        ["Above the estimate", "Below the estimate"],
        default=None,
    )
    return out


def days_logged_weeks(nutrition: pd.DataFrame) -> pd.DataFrame:
    usable = nutrition[_usable(nutrition)].copy()
    weeks = pd.date_range(
        monday_of(nutrition["date"].min()), monday_of(nutrition["date"].max()), freq="7D"
    )
    counts = monday_of(usable["date"]).value_counts().reindex(weeks, fill_value=0)
    return pd.DataFrame(
        {
            "start": weeks,
            "end": weeks + pd.Timedelta(days=7),
            "days": counts.to_numpy(),
        }
    )


def macro_trends(nutrition: pd.DataFrame) -> pd.DataFrame:
    """28-day means (≥ 20 days) over days with macros logged: a lower bound, "at least" (D49).
    Beside them, the share of those days whose macros are complete."""
    counted = _usable(nutrition) & nutrition["macros_logged"].fillna(False).astype(bool)
    out = None
    for label, column in (("Protein", "protein_g"), ("Carbs", "carbs_g"), ("Fat", "fat_g")):
        series = _daily_series(nutrition, column, counted)
        mean = series.rolling(MACRO_DAYS, min_periods=MACRO_MIN).mean()
        if out is None:
            out = pd.DataFrame({"date": series.index})
        out[label] = mean.to_numpy()
    complete = pd.Series(
        nutrition["macros_complete"].astype("float64").where(counted).to_numpy(),
        index=pd.DatetimeIndex(nutrition["date"]),
    ).reindex(out["date"])
    out["complete_share"] = complete.rolling(MACRO_DAYS, min_periods=MACRO_MIN).mean().to_numpy()
    return out


def weight_trend(tables: Tables) -> pd.DataFrame | None:
    """Weigh-ins and their 7-day trailing mean (≥ 3 weigh-ins); one row per date."""
    weights = tables.get("daily_body_weight")
    if weights is None:
        return None
    series = pd.Series(
        weights["weight_kg"].astype("float64").to_numpy(), index=pd.DatetimeIndex(weights["date"])
    )
    series = series[~series.index.duplicated(keep="last")].sort_index()
    daily = series.reindex(pd.date_range(series.index.min(), series.index.max(), freq="D"))
    return pd.DataFrame(
        {
            "date": daily.index,
            "weigh_in": daily.to_numpy(),
            "average": daily.rolling(WEIGHT_DAYS, min_periods=WEIGHT_MIN).mean().to_numpy(),
        }
    )


FOOD_RECOVERY_MIN_VALUES = 5  # a week's value needs 5 days with a value; else blank, never 0
FOOD_RECOVERY_LABELS = {
    "intake_vs_estimate": "intake against the estimate",
    "alcohol_days": "alcohol",
    "hrv": "HRV",
    "rhr": "resting HR",
    "recovery": "check-ins",
}


def _weekly_median(dates: pd.Series, values: pd.Series, weeks: pd.DatetimeIndex) -> np.ndarray:
    known = values.notna()
    grouped = values[known].astype("float64").groupby(monday_of(dates[known]))
    medians = grouped.median().where(grouped.count() >= FOOD_RECOVERY_MIN_VALUES)
    return medians.reindex(weeks).to_numpy()


def food_recovery_weeks(tables: Tables, today: pd.Timestamp) -> pd.DataFrame | None:
    """Food and recovery side by side, one row per finished Monday-to-Sunday week (D71). Values in
    their own units, not scores, so slow trends show. Nothing here compares or relates them.

    From the earliest week with food, HRV, resting HR or a check-in to the last finished week.
    None without a food log."""
    nutrition = tables.get("daily_nutrition")
    if nutrition is None:
        return None
    baseline = tables.get("recovery_baseline")
    morning = tables.get("journal_morning")
    usable = nutrition[_usable(nutrition)]
    sources: dict[str, tuple[pd.Series, pd.Series]] = {}
    if baseline is not None:
        finished = ~baseline["partial"].fillna(False).astype(bool)
        for name, metric in (("hrv", "hrv_last_night_avg"), ("rhr", "rhr_bpm")):
            part = baseline[(baseline["metric"] == metric) & finished & baseline["value"].notna()]
            sources[name] = (part["date"], part["value"])
    if morning is not None:
        rated = morning[morning["recovery"].notna()]
        sources["recovery"] = (rated["entry_date"], rated["recovery"])
    firsts = [dates.min() for dates, _ in sources.values() if len(dates)]
    firsts += [usable["date"].min()] if len(usable) else []
    weeks = pd.DatetimeIndex([])
    if firsts:
        weeks = pd.date_range(
            monday_of(min(firsts)), monday_of(today) - pd.Timedelta(days=7), freq="7D"
        )
    out = pd.DataFrame({"start": weeks, "end": weeks + pd.Timedelta(days=7)})
    out["middle"] = out["start"] + pd.Timedelta(hours=84)  # where a weekly point sits
    balance = energy_balance_weeks(nutrition).set_index("start")["average"]
    out["intake_vs_estimate"] = balance.reindex(weeks).to_numpy()
    out["alcohol_days"] = np.nan
    if "alcohol_g" in nutrition:  # tables built before M10 have no alcohol column
        week = monday_of(usable["date"])
        days = usable.groupby(week).size()
        hits = (usable["alcohol_g"] > 0).groupby(week).sum().astype("float64")
        enough = days >= FOOD_RECOVERY_MIN_VALUES
        out["alcohol_days"] = hits.where(enough).reindex(weeks).to_numpy()
    for name in ("hrv", "rhr", "recovery"):
        dates, values = sources.get(name, (pd.Series(dtype="datetime64[us]"), pd.Series()))
        out[name] = _weekly_median(dates, values, weeks)
    return out


def food_recovery_missing(frame: pd.DataFrame, nutrition: pd.DataFrame | None) -> list[str]:
    """What the section's panels have no value for in these weeks, for the caption."""
    missing = [label for name, label in FOOD_RECOVERY_LABELS.items() if frame[name].isna().all()]
    if nutrition is not None and "alcohol_g" not in nutrition and "alcohol" in missing:
        missing[missing.index("alcohol")] = "alcohol (run `coach rebuild`)"
    return missing


def food_recovery_table(frame: pd.DataFrame) -> pd.DataFrame:
    """The section's table view: the same numbers as the panels."""
    return pd.DataFrame(
        {
            "Week of": frame["start"].dt.date,
            "Intake against MacroFactor's estimate, kcal a day": frame[
                "intake_vs_estimate"
            ].round(),
            "Days with alcohol logged": frame["alcohol_days"],
            "HRV, weekly median": frame["hrv"],
            "Resting HR, weekly median, bpm": frame["rhr"],
            "Morning recovery rating, weekly median": frame["recovery"],
        }
    )


def since(frame: pd.DataFrame, preset: str, column: str = "date") -> pd.DataFrame:
    """The last part of a table with one row per date or week, by a Nutrition preset."""
    count = NUTRITION_RANGES.get(preset)
    if not count or frame.empty:
        return frame.reset_index(drop=True)
    start = frame[column].max() - pd.Timedelta(weeks=count)
    return frame[frame[column] > start].reset_index(drop=True)


# --- Data ------------------------------------------------------------------------------------


def coverage_table(tables: Tables) -> pd.DataFrame | None:
    coverage = tables.get("coverage")
    if coverage is None:
        return None
    return coverage.rename(
        columns={
            "year": "Year",
            "days_requested": "Days requested",
            "days_daily_summary": "Daily summary",
            "days_sleep": "Sleep",
            "days_hrv": "HRV",
            "activities": "Activities",
            "with_details": "With details",
            "with_fit": "With FIT file",
            "with_watch_rpe": "With watch RPE",
            "devices": "Devices",
        }
    )


def validation_counts(tables: Tables) -> pd.DataFrame | None:
    report = tables.get("validation_report")
    if report is None:
        return None
    return (
        report.groupby(["table", "check"], as_index=False)
        .size()
        .rename(columns={"table": "Table", "check": "Check", "size": "Rows"})
    )


def validation_rows(tables: Tables, hide_day: pd.Timestamp | None = None) -> pd.DataFrame | None:
    """The report's rows. `hide_day`: leave out wellness values of that date (D48)."""
    report = tables.get("validation_report")
    if report is None:
        return None
    if hide_day is not None:
        keep = ~((report["table"] == "daily_wellness") & (report["key"] == _iso(hide_day)))
        report = report[keep]
    return report.reset_index(drop=True)


def unknown_activity_types(tables: Tables) -> pd.DataFrame | None:
    report = tables.get("validation_report")
    if report is None:
        return None
    part = report[report["check"] == "unknown_activity_type"]
    return part[["key", "value"]].rename(columns={"key": "Activity type", "value": "Activities"})


# --- the referee (M9) ------------------------------------------------------------------------

RUNNING_GROUPS = ("run", "trail_run")
ON_FOOT_GROUPS = ("run", "trail_run", "walk_hike")


def referee_card(tables: Tables, today: pd.Timestamp) -> dict | None:
    """Today's card as the phone shows it: the newest card made for today, resolved with today's
    synced check-in (the same `resolve` as the phone's, D63). None without a card for today."""
    table = tables.get("referee")
    if table is None:
        return None
    rows = table[table["date"] == pd.Timestamp(today).normalize()]
    if rows.empty:
        return None
    plan = json.loads(rows.iloc[0]["latest_plan"])
    answers = None
    morning = tables.get("journal_morning")
    if morning is not None:
        found = morning[morning["entry_date"] == pd.Timestamp(today).normalize()]
        if len(found):
            answers = answers_from_row(found.iloc[-1])
    return {"made_at": plan["made_at"], "card": resolve(plan, answers)}


def last_referee_date(tables: Tables) -> pd.Timestamp | None:
    return _last_of(tables, "referee", "date")


def _strength_word(row) -> str:
    if row["strength_none"]:
        return "none"
    rung = row.get("strength_rung")
    if rung is not None and not pd.isna(rung):  # rules version 3: the planner's rung (D106)
        return "rung 0, as planned" if rung == 0 else f"rung {int(rung)}"
    steps = row["strength_steps"]
    if pd.isna(steps) or steps == 0:
        return "as MacroFactor plans"
    return f"{int(steps)} set{'' if steps == 1 else 's'} fewer"


def referee_week(tables: Tables, today: pd.Timestamp) -> pd.DataFrame | None:
    """This Monday-to-Sunday week, one row per day with a card (the card that counts)."""
    table = tables.get("referee")
    if table is None:
        return None
    start = monday_of(today)
    part = table[(table["date"] >= start) & (table["date"] <= start + pd.Timedelta(days=6))]
    if part.empty:
        return None
    return pd.DataFrame(
        {
            "Date": [day_text(d) for d in part["date"]],
            "Check-in": ["yes" if c else "no" for c in part["check_in"]],
            "Running": [OUTCOME_WORDS.get(o, o) for o in part["running_outcome"]],
            "Strength": [_strength_word(row) for _, row in part.iterrows()],
            "Hill suggestion": ["yes" if h else "-" for h in part["hill_suggestion"]],
            "Changed a plan": ["yes" if c else "no" for c in part["changed"]],
        }
    )


def referee_swaps(tables: Tables, easy: str, hills: str) -> pd.DataFrame:
    """Runs done with one of the generic workouts (M9 scope item 5): date and workout."""
    workouts = tables.get("activity_workouts")
    sessions = tables.get("session_load")
    empty = pd.DataFrame({"date": pd.Series(dtype="datetime64[us]"), "workout": []})
    if workouts is None or sessions is None:
        return empty
    names = {easy.casefold(): easy, hills.casefold(): hills}
    keys = workouts["workout_name"].astype("string").str.strip().str.casefold()
    found = workouts.assign(key=keys)
    found = found[found["key"].isin(list(names))]
    runs = sessions[sessions["sport_group"].isin(RUNNING_GROUPS)][["activity_id", "date"]]
    joined = found.merge(runs, on="activity_id", how="inner")
    return pd.DataFrame({"date": joined["date"], "workout": joined["key"].map(names)})


def climb_by_week(tables: Tables) -> pd.Series:
    """Climb on foot (runs and hikes) per Monday-to-Sunday week, by its Monday."""
    sessions = tables.get("session_load")
    if sessions is None:
        return pd.Series(dtype="float64")
    feet = sessions[sessions["sport_group"].isin(ON_FOOT_GROUPS)]
    return feet.groupby(monday_of(feet["date"]))["elevation_gain_m"].sum()


def referee_weeks(
    tables: Tables, today: pd.Timestamp, easy: str, hills: str, weeks: int = 8
) -> pd.DataFrame | None:
    """The last weeks: phase, cards, how often the card changed anything, the strength level,
    the climb against its target, and the swaps to the generic workouts."""
    table = tables.get("referee")
    if table is None:
        return None
    swaps = referee_swaps(tables, easy, hills)
    swap_weeks = monday_of(swaps["date"]) if len(swaps) else pd.Series(dtype="datetime64[us]")
    climbs = climb_by_week(tables)
    rows = []
    first = monday_of(today) - pd.Timedelta(weeks=weeks - 1)
    for number in range(weeks):
        start = first + pd.Timedelta(weeks=number)
        part = table[(table["date"] >= start) & (table["date"] <= start + pd.Timedelta(days=6))]
        if part.empty:
            continue
        steps = part.loc[~part["strength_none"].astype(bool), "strength_steps"].dropna()
        target = part["climb_target_m"].dropna()
        week_swaps = swaps[swap_weeks == start] if len(swaps) else swaps
        rows.append(
            {
                "Week": f"{date_text(start)}" + (" (so far)" if start == monday_of(today) else ""),
                "Phase": ", ".join(dict.fromkeys(part["phase"].dropna())),
                "Days with a card": len(part),
                "With a check-in": int(part["check_in"].sum()),
                "Changed": int(part["changed"].sum()),
                "Strength steps (median)": f"{steps.median():g}" if len(steps) else "-",
                "No strength": int(part["strength_none"].sum()),
                "Climb": f"{_whole(climbs.get(start, 0.0))} m",
                "Climb target": f"{_whole(target.iloc[-1])} m" if len(target) else "none yet",
                f'"{easy}" runs': int((week_swaps["workout"] == easy).sum()),
                f'"{hills}" runs': int((week_swaps["workout"] == hills).sum()),
            }
        )
    return pd.DataFrame(rows) if rows else None


def _steps(count: int) -> str:
    return f"{count} step{'' if count == 1 else 's'}"


def referee_settings_table(s) -> pd.DataFrame:
    """The referee's settings in use ([referee] in config.toml, or the defaults)."""
    race = s.race_day()
    rows = [
        ("Race date", day_text(race) + f" {race.year}" if race else "none: no taper or race week"),
        ("Taper from", f"{s.taper_days} days before the race (race week: no strength)"),
        ("Steps by phase", f"base {s.steps_base}, build {s.steps_build}, peak {s.steps_peak}, "
         f"taper {s.steps_taper}"),
        ("Running up", f"{s.running_up_ratio:g} × the weekly average of the {s.running_up_weeks} "
         f"weeks before, and {s.running_up_min:g} more: {_steps(s.steps_running_up)}"),
        ("Watch", f"trend sustained on {s.watch_sustained_days} of 7 days, or HRV and resting HR "
         f"strong on {s.watch_strong_days}: {_steps(s.steps_watch)}"),
        ("Hard stretch", f"{s.check_ins_past} check-ins of 7 past a cut-off: "
         f"{_steps(s.steps_check_ins)}"),
        ("Today's check-in", f"{_steps(s.steps_answer)} per answer past its cut-off, "
         f"{s.steps_illness} for illness above the neck, {s.steps_injury} for an injury "
         "limiting strength"),
        ("Running easy only from", f"{s.easy_answers} answers past their cut-offs"),
        ("Single-run heads-up", f"{s.run_step * 100:g} % over the longest of {s.run_days} days"),
        ("Climb target", f"the {s.climb_weeks}-week average + {s.climb_step_m:g} m, up to "
         f"{s.climb_peak_m:g} m"),
        ("Generic workouts", f'"{s.easy_workout}", "{s.hills_workout}"'),
        ("Reviews due", ", ".join(f"{w} weeks" for w in s.review_weeks) + " and phase changes"),
    ]  # fmt: skip
    return pd.DataFrame(rows, columns=["Setting", "Value"])


def settings_table(settings) -> pd.DataFrame:
    """The settings the numbers were built with (`config.toml`, or the defaults)."""
    load, recovery = settings.load, settings.recovery
    rows = [
        ("HR max", f"{load.hr_max:g} bpm"),
        ("Resting HR when too few values", f"{load.hr_rest_fallback:g} bpm"),
        ("Baseline window", f"{recovery.baseline_days} days"),
        ("Values a baseline needs", str(recovery.baseline_min_values)),
        ("Notable from", f"{recovery.notable:g} spreads"),
        ("Large from", f"{recovery.large:g} spreads"),
        ("Sustained 7-day trend from", f"{recovery.sustained:g} spreads"),
        ("Check-in: recovery at or below", "3 of 10"),
        ("Check-in: sleep quality at or below", "2 of 5"),
        ("Check-in: fatigue, soreness or life stress at or above", "4 of 5"),
    ]
    return pd.DataFrame(rows, columns=["Setting", "Value"])
