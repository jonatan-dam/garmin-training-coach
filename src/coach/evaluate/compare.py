"""The model comparison, note version 2 (D76-D78, D84): `coach model compare`, as data and text.

Every rule here is fixed in `docs/preregistration/m11.md` (sections 8-10), committed before any
model ran on real data. Constants, not settings: a change is a new version of the note, with a
date and a reason. Layout is free; the figures, the rules and the fixed texts are not.

It reads the processed tables of the note's section 2 and writes only to the evaluation record
(`evaluate.frozen`): from version 2 each finished stretch is stored the first time it is shown,
and shown as stored from then on, with one more line when today's data give other figures. It
feeds nothing into the referee and never reaches the phone or Today (D78, D84).

- Error: the mean absolute error, the average miss. Less error: 1 - the first's error / the
  second's, on exactly the same rows.
- The range: 2,000 resamples of whole test weeks with fixed seeds, the middle 90 % of them.
- Verdicts only on finished 12-week stretches with at least 40 rows: "better in this data" at
  10 % less error or more with the range above 0, "worse in this data" the other way round,
  otherwise "no clear difference". Between stretches the figures read "so far".
- Food is kept when T1's comparison 4 reads "better in this data" in two stretches in a row.

What it shows was seen together in this data; it does not show what one thing does to another.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import date

import numpy as np
import pandas as pd

from coach.analysis.deviations import FOOTER
from coach.analysis.nutrition_review import round_half_away
from coach.evaluate.frozen import EvaluationStore
from coach.evaluate.walk_forward import (
    MIN_TRAINING_ROWS,
    T2_FORWARD,
    WalkForward,
    Window,
    in_window,
    walk_forward,
    weights_fit,
    windows_of,
)
from coach.models.inputs import (
    MODEL_NOTE_VERSION,
    RATING,
    T2_FORWARD_FROM,
    TARGETS,
    Target,
    hrv_targets,
    rating_targets,
)

# Section 9.
STRETCH_WEEKS = 12
MIN_STRETCH_ROWS = 40
RESAMPLES = 2000
SEED = 20261107  # stretch s of comparison k in window w uses SEED + 1000 w + 10 s + k
MAX_DROPPED = 100
PERCENTILES = (5, 95)
BAR = 10.0  # less error, in % (question 2)

BETTER = "better in this data"
WORSE = "worse in this data"
NO_CLEAR = "no clear difference"
TOO_FEW = "too few"
SO_FAR = "so far"
INCOMPLETE = "incomplete"
FINISHED = "finished"

# Section 10, when data is missing.
NOT_IMPORTED = "skipped: the food log is not imported"
NOT_BUILT = "skipped: run `coach rebuild` to build the food and weight features"
NOT_COVERED = "no test row the food export covers yet"
NO_FOOD_SET = "no covered test row has all three food trends yet"  # comparison 4 (W-choice)
NO_TEST_ROW = "no test row yet"
NO_TEST_WEEK = "no finished test week yet"
RECOMPUTED = "recomputed on today's data:"  # section 10, version 2

FOOTER_LINES = (
    "Errors are average misses, on the same days for both sides; less error = 1 − the first's "
    "error ÷ the second's.",
    "A verdict needs 10 % less error with a 90 % range above 0, and is read only on fixed "
    "12-week stretches. At most about 1 verdict in 10 can look like a difference by chance alone.",
    "Food and weigh-ins reach the PC with MacroFactor's export: the food comparisons stop at its "
    "last logged day.",
    "HRV scores are the watch's measurement against your usual, not the truth about recovery.",
    "T2's history nights were looked at before (M7's trial, M10's review): a lead, not a test.",
    "A weight shows what goes with the target once the other inputs are known; inputs that move "
    "together share their weight.",
    FOOTER,
)


@dataclass(frozen=True)
class ComparisonSpec:
    k: int
    label: str
    first: str  # a prediction column of the walk-forward
    second: str
    rows: str  # "all", "covered" (food covered) or "full" (covered with the three food trends)


COMPARISONS = (
    ComparisonSpec(1, 'without food / "usual"', "without_food", "usual", "all"),
    ComparisonSpec(2, 'without food / "yesterday"', "without_food", "yesterday", "all"),
    ComparisonSpec(3, "with / without food, covered", "with_food", "without_food", "covered"),
    ComparisonSpec(4, "with / without food, food set", "with_food", "without_food", "full"),
)
FOOD_COMPARISONS = (3, 4)

INPUT_LABELS = {
    "hrv_score": "HRV score, last night",
    "hrv_trend_score": "HRV 7-day trend score",
    "sleep_score": "sleep score, last night",
    "rhr_score": "resting-HR score, the day before",
    "stress_score": "stress score, the day before",
    "trimp_1d": "TRIMP, the day before",
    "trimp_7d": "TRIMP, 7 days",
    "trimp_28d": "TRIMP, 28 days",
    "strength_sessions_7d": "strength sessions, 7 days",
    "weekend": "weekend",
    "weight_7d": "weight, 7-day mean",
    "weight_change_28d": "weight change, 28 days",
    "rating_prev": "rating the day before",
    "illness_prev": "illness the day before",
    "kcal_28d": "kcal, 28-day mean",
    "kcal_7d_vs_28d": "kcal, 7-day against 28-day mean",
    "protein_28d": "protein, 28-day mean",
    "days_logged_7": "days logged of 7",
}
# T2 is predicted on the evening of P-1: its night is the one before the target night.
T2_INPUT_LABELS = INPUT_LABELS | {
    "hrv_score": "HRV score, the night before",
    "hrv_trend_score": "HRV 7-day trend score, the night before",
    "sleep_score": "sleep score, the night before",
}


@dataclass(frozen=True)
class Stretch:
    s: int
    first_week: pd.Timestamp
    last_week: pd.Timestamp
    weeks: int
    rows: int
    status: str  # FINISHED, SO_FAR or INCOMPLETE
    verdict: str  # a verdict, "too few", "too few (n rows)", SO_FAR or INCOMPLETE
    errors: tuple[float | None, float | None] = (None, None)  # first, second; two decimals
    less: float | None = None  # %, one decimal
    low: float | None = None
    high: float | None = None
    dropped: int = 0
    stored: date | None = None  # finished: when it was first stored (version 2)
    recomputed: Stretch | None = None  # today's figures, when they differ from the stored ones


@dataclass(frozen=True)
class ComparisonResult:
    k: int
    label: str
    rows: int
    weeks: int
    stretches: tuple[Stretch, ...] = ()
    message: str | None = None  # skipped, or no rows


@dataclass(frozen=True)
class WindowResult:
    window: Window
    weeks: tuple[pd.Timestamp, ...]  # the window's finished test weeks
    rows: int
    comparisons: tuple[ComparisonResult, ...]


@dataclass(frozen=True)
class Weights:
    rows: int
    through: pd.Timestamp  # the last date the fit could see
    without_food: tuple[tuple[str, float], ...]
    with_food: tuple[tuple[str, float], ...] | None
    with_food_message: str | None = None


@dataclass(frozen=True)
class TargetResult:
    target: Target
    rows: int
    first_week: pd.Timestamp | None
    message: str | None  # too few targets, or no finished test week
    windows: tuple[WindowResult, ...]
    food_line: str | None  # T1 only
    weights: Weights | None  # None: "too few"


@dataclass(frozen=True)
class Report:
    version: int
    today: pd.Timestamp
    header: tuple[str, ...]
    targets: tuple[TargetResult, ...]
    footer: tuple[str, ...]


# --- text helpers ---------------------------------------------------------------------------------


def day_text(day) -> str:
    day = pd.Timestamp(day)
    return f"{day:%a} {day.day} {day:%b %Y}"


def _percent(value: float) -> float | None:
    return round_half_away(100 * value, 1)


# --- the food state (section 10, "When data is missing") ------------------------------------------


def food_state(tables) -> str | None:
    """None when the food comparisons can run; else the text they read."""
    if tables.get("daily_nutrition") is None:
        return NOT_IMPORTED
    if "nutrition_features" not in tables.frames or "weight_features" not in tables.frames:
        return NOT_BUILT
    return None


# --- one stretch (section 9) ----------------------------------------------------------------------


def verdict(less: float | None, low: float | None, high: float | None) -> str:
    """On the rounded values: 10.0 % or more with the low end above 0.0 %, or the mirror."""
    if less is None or low is None or high is None:
        return TOO_FEW
    if less >= BAR and low > 0:
        return BETTER
    if less <= -BAR and high < 0:
        return WORSE
    return NO_CLEAR


def resampled_range(
    seed: int, first_sums: np.ndarray, second_sums: np.ndarray
) -> tuple[float | None, float | None, int]:
    """(low %, high %, dropped). Each resample draws m of the m weeks with repeats and computes
    1 - the first's summed absolute errors / the second's over the drawn weeks' rows."""
    m = len(first_sums)
    rng = np.random.default_rng(seed)
    kept, dropped = [], 0
    for _ in range(RESAMPLES):
        draws = np.bincount(rng.integers(0, m, size=m), minlength=m)
        second = float(draws @ second_sums)
        if second == 0:
            dropped += 1
            continue
        kept.append(1 - float(draws @ first_sums) / second)
    if dropped > MAX_DROPPED or not kept:
        return None, None, dropped
    low, high = np.percentile(np.asarray(kept), PERCENTILES)
    return _percent(low), _percent(high), dropped


def stretch(
    seed: int, s: int, part: pd.DataFrame, weeks: list[pd.Timestamp], status: str
) -> Stretch:
    """`part`: the stretch's rows with `week`, `first` and `second` absolute errors."""
    rows = len(part)
    base = dict(s=s, first_week=weeks[0], last_week=weeks[-1], weeks=len(weeks), rows=rows)
    if rows < MIN_STRETCH_ROWS:  # only its counts, finished or not (W4)
        found = f"{TOO_FEW} ({rows} rows)" if status == FINISHED else status
        return Stretch(**base, status=status, verdict=found)
    first, second = float(part["first"].mean()), float(part["second"].mean())
    errors = (round_half_away(first, 2), round_half_away(second, 2))
    pending = status if status != FINISHED else None
    if second == 0:
        return Stretch(**base, status=status, verdict=pending or TOO_FEW, errors=errors)
    less = _percent(1 - first / second)
    by_week = part.groupby("week")[["first", "second"]].sum().reindex(weeks)
    low, high, dropped = resampled_range(
        seed, by_week["first"].to_numpy(dtype="float64"), by_week["second"].to_numpy("float64")
    )
    found = verdict(less, low, high) if pending is None else pending
    return Stretch(
        **base,
        status=status,
        verdict=found,
        errors=errors,
        less=less,
        low=low,
        high=high,
        dropped=dropped,
    )


def stretches(window: Window, k: int, part: pd.DataFrame) -> tuple[Stretch, ...]:
    """Stretch s holds the comparison's weeks 12(s-1)+1 .. 12s: the window's test weeks with at
    least one of its rows. A stretch with all 12 is finished; the last one reads "so far", or
    "incomplete" in a closed window."""
    weeks = sorted(pd.Timestamp(w) for w in part["week"].unique())
    found = []
    for s, start in enumerate(range(0, len(weeks), STRETCH_WEEKS), start=1):
        chunk = weeks[start : start + STRETCH_WEEKS]
        if len(chunk) == STRETCH_WEEKS:
            status = FINISHED
        else:
            status = INCOMPLETE if window.closed else SO_FAR
        rows = part[part["week"].isin(chunk)]
        seed = SEED + 1000 * window.w + 10 * s + k
        found.append(stretch(seed, s, rows, chunk, status))
    return tuple(found)


# --- comparisons and windows ----------------------------------------------------------------------


def comparison_rows(predictions: pd.DataFrame, spec: ComparisonSpec) -> pd.DataFrame:
    """The comparison's rows (section 8) with both sides' absolute errors, one row per date:
    both sides are always scored on exactly these rows."""
    if spec.rows == "covered":
        predictions = predictions[predictions["food_covered"].to_numpy(dtype=bool)]
    elif spec.rows == "full":
        predictions = predictions[predictions["food_full"].to_numpy(dtype=bool)]
    target = predictions["target"].to_numpy(dtype="float64")
    first = np.abs(predictions[spec.first].to_numpy(dtype="float64") - target)
    second = np.abs(predictions[spec.second].to_numpy(dtype="float64") - target)
    both = np.isfinite(first) & np.isfinite(second)  # never one side on a row the other lacks
    return pd.DataFrame(
        {
            "date": predictions["date"].to_numpy()[both],
            "week": predictions["week"].to_numpy()[both],
            "first": first[both],
            "second": second[both],
        }
    )


def compare(
    window: Window, spec: ComparisonSpec, predictions: pd.DataFrame, food: str | None
) -> ComparisonResult:
    """One comparison in one window: both sides on exactly the same rows."""
    if spec.k in FOOD_COMPARISONS and food is not None:
        return ComparisonResult(spec.k, spec.label, 0, 0, message=food)
    part = comparison_rows(predictions, spec)
    weeks = int(part["week"].nunique())
    if part.empty:
        if spec.k == 3:
            message = NOT_COVERED
        elif spec.k == 4:
            covered = predictions["food_covered"].to_numpy(dtype=bool).any()
            message = NO_FOOD_SET if covered else NOT_COVERED
        else:
            message = NO_TEST_ROW
        return ComparisonResult(spec.k, spec.label, 0, 0, message=message)
    return ComparisonResult(spec.k, spec.label, len(part), weeks, stretches(window, spec.k, part))


def window_predictions(window: Window, result: WalkForward) -> pd.DataFrame:
    keep = [in_window(window, pd.Timestamp(w)) for w in result.predictions["week"]]
    return result.predictions[np.asarray(keep, dtype=bool)]


def window_result(window: Window, result: WalkForward, food: str | None) -> WindowResult:
    weeks = tuple(w for w in result.weeks if in_window(window, w))
    predictions = window_predictions(window, result)
    comparisons = tuple(compare(window, spec, predictions, food) for spec in COMPARISONS)
    return WindowResult(window, weeks, len(predictions), comparisons)


def food_line(windows: tuple[WindowResult, ...]) -> str:
    """Section 9: kept after "better in this data" on T1's comparison 4 in two finished
    stretches in a row; the first such pair is named."""
    for window in windows:
        found = next((c for c in window.comparisons if c.k == 4), None)
        if found is None:
            continue
        for a, b in zip(found.stretches, found.stretches[1:], strict=False):
            if a.status == b.status == FINISHED and a.verdict == b.verdict == BETTER:
                return f"Food: kept, stretches {a.s} and {b.s} read better in this data."
    return "Food: not kept so far."


def _ordered(weights: dict[str, float]) -> tuple[tuple[str, float], ...]:
    """Two decimals, largest size first, ties in section 4's order."""
    rounded = [(name, round_half_away(value, 2)) for name, value in weights.items()]
    order = sorted(range(len(rounded)), key=lambda i: (-abs(rounded[i][1]), i))
    return tuple(rounded[i] for i in order)


def weights(result: WalkForward, food: str | None) -> Weights | None:
    fitted = weights_fit(result, with_food=food is None)
    if fitted is None:
        return None
    rows, through, without, with_food = fitted
    return Weights(
        rows,
        through,
        _ordered(without.weights()),
        _ordered(with_food.weights()) if with_food is not None else None,
        food,
    )


def target_result(target: Target, tables, today, food: str | None) -> TargetResult:
    result = walk_forward(target, tables, today, with_food=food is None)
    rows = len(result.rows)
    windows = windows_of(target)
    message = None
    if result.first_week is None:
        message = (
            f"too few: {rows} {target.rows_name}; {MIN_TRAINING_ROWS} are needed before the "
            "first test week"
        )
    elif not result.weeks:
        message = f"{NO_TEST_WEEK}: the first is the week of {day_text(result.first_week)}"
    found = () if message else tuple(window_result(w, result, food) for w in windows)
    return TargetResult(
        target,
        rows,
        result.first_week,
        message,
        found,
        food_line(found) if target.key == RATING.key else None,
        None if message else weights(result, food),
    )


# --- the header (section 10) ----------------------------------------------------------------------


def header(tables, today) -> tuple[str, ...]:
    ratings = rating_targets(tables)
    journal = tables.get("journal_morning")
    seen_first = 0
    if journal is not None and "saw_garmin_first" in journal and len(ratings):
        rated = journal[journal["recovery"].notna()].drop_duplicates("entry_date", keep="last")
        seen_first = int(rated["saw_garmin_first"].astype("object").eq("yes").sum())
    if len(ratings):
        check_ins = (
            f"Check-ins: {len(ratings)} from {day_text(ratings.index.min())}; Garmin's scores "
            f"seen first on {seen_first}."
        )
    else:
        check_ins = "Check-ins: none yet."
    scores = hrv_targets(tables)
    hrv = (
        f"HRV scores: {len(scores)} nights from {day_text(scores.index.min())}."
        if len(scores)
        else "HRV scores: none yet."
    )
    return (
        f"Model comparison, as of {day_text(today)}; note version {MODEL_NOTE_VERSION}",
        check_ins,
        hrv,
        _food_header(tables),
        _weight_header(tables),
    )


def _food_header(tables) -> str:
    state = food_state(tables)
    features = tables.get("nutrition_features")
    if state == NOT_IMPORTED or (state is None and features is None):
        return "Food: the food log is not imported."
    if "nutrition_features" not in tables.frames:
        return "Food: run `coach rebuild` to build the food features."
    last = features.sort_values("date").iloc[-1]
    export = last["export_ts"]
    exported = f", from the export of {day_text(export)}" if pd.notna(export) else ""
    return f"Food: features up to {day_text(last['date'])}{exported}."


def _weight_header(tables) -> str:
    if "weight_features" not in tables.frames and tables.get("daily_nutrition") is not None:
        return "Weight: run `coach rebuild` to build the weight features."
    features = tables.get("weight_features")
    if features is None:
        return "Weight: no weigh-ins."
    return f"Weight: features up to {day_text(features['date'].max())}."


# --- the report -----------------------------------------------------------------------------------


def model_report(
    tables,
    today,
    target_keys=("rating", "hrv"),
    store: EvaluationStore | None = None,
    now: str | None = None,
) -> Report:
    """The report as data. `tables` is `views.Tables` read with `MODEL_TABLE_FILES`; `today`
    is the local date of the run (a week is finished when its Sunday is before it). With
    `store`, finished stretches are stored the first time they are shown and shown as stored
    (section 10, version 2); `now` is when (ISO, local). Without it nothing is stored."""
    today = pd.Timestamp(today).normalize()
    food = food_state(tables)
    results = tuple(target_result(TARGETS[key], tables, today, food) for key in target_keys)
    if store is not None:
        when = now or f"{today.date().isoformat()}T00:00:00"
        results = tuple(_frozen_target(result, store, when) for result in results)
    return Report(MODEL_NOTE_VERSION, today, header(tables, today), results, FOOTER_LINES)


# --- finished stretches, as first stored (section 10, version 2) ----------------------------------


def stretch_figures(found: Stretch) -> dict:
    """What is stored of a finished stretch, as JSON reads it back."""
    figures = {
        "rows": found.rows,
        "weeks": found.weeks,
        "errors": list(found.errors),
        "less": found.less,
        "low": found.low,
        "high": found.high,
        "dropped": found.dropped,
        "verdict": found.verdict,
    }
    return json.loads(json.dumps(figures, sort_keys=True))


def _as_stored(found: Stretch, figures: dict, stored_on: date) -> Stretch:
    return replace(
        found,
        rows=figures["rows"],
        weeks=figures["weeks"],
        errors=tuple(figures["errors"]),
        less=figures["less"],
        low=figures["low"],
        high=figures["high"],
        dropped=figures["dropped"],
        verdict=figures["verdict"],
        stored=stored_on,
    )


def _frozen_comparison(
    target: Target, window: Window, comparison: ComparisonResult, store, now: str
) -> ComparisonResult:
    shown = []
    for found in comparison.stretches:
        if found.status != FINISHED:
            shown.append(found)
            continue
        key = (MODEL_NOTE_VERSION, target.key, window.w, comparison.k, found.s)
        current = stretch_figures(found)
        stored = store.model_stretch(*key)
        if stored is None:
            store.add_model_stretch(
                *key, found.first_week.date(), found.last_week.date(), current, now
            )
            shown.append(replace(found, stored=date.fromisoformat(now[:10])))
            continue
        kept = _as_stored(found, stored.figures, stored.stored_on)
        shown.append(replace(kept, recomputed=found) if current != stored.figures else kept)
    return replace(comparison, stretches=tuple(shown))


def _frozen_target(result: TargetResult, store, now: str) -> TargetResult:
    windows = tuple(
        replace(
            w,
            comparisons=tuple(
                _frozen_comparison(result.target, w.window, c, store, now) for c in w.comparisons
            ),
        )
        for w in result.windows
    )
    food = food_line(windows) if result.target.key == RATING.key else None  # the stored verdicts
    return replace(result, windows=windows, food_line=food)


def _number(value, places: int = 2) -> str:
    return "-" if value is None else f"{value:.{places}f}"


def _figures_text(stretch: Stretch) -> str:
    if stretch.errors[0] is None:  # a stretch under 40 rows: only its counts
        return f"{'':>13}{'':>12}{'':>17}"
    errors = f"{_number(stretch.errors[0])} / {_number(stretch.errors[1])}"
    less = "-" if stretch.less is None else f"{stretch.less:.1f} %"
    spread = "-" if stretch.low is None else f"{stretch.low:.1f} to {stretch.high:.1f} %"
    return f"{errors:>13}{less:>12}{spread:>17}"


def _stretch_line(stretch: Stretch) -> str:
    span = f"weeks {STRETCH_WEEKS * (stretch.s - 1) + 1}-{STRETCH_WEEKS * stretch.s}"
    figures = _figures_text(stretch)
    stored = f"; stored {day_text(stretch.stored)}" if stretch.stored is not None else ""
    line = f"         {span:<13}{stretch.weeks:>6}{stretch.rows:>6}{figures}   {stretch.verdict}"
    line += stored
    if stretch.recomputed is not None:  # version 2: today's figures, after the stored ones
        now = stretch.recomputed
        line += (
            f"\n           {RECOMPUTED} weeks {now.weeks}, rows {now.rows},"
            f"{_figures_text(now)}   {now.verdict}"
        )
    return line


COLUMNS_LINE = (
    f"         {'':<13}{'weeks':>6}{'rows':>6}{'errors':>13}{'less error':>12}{'90 % range':>17}"
)


def _window_lines(window: WindowResult) -> list[str]:
    title = f"    {window.window.name} ({window.window.role})"
    if not window.weeks:
        start = f", from {day_text(T2_FORWARD_FROM)}" if window.window.w == T2_FORWARD.w else ""
        return [f"{title}{start}: {NO_TEST_WEEK}"]
    lines = [
        f"{title}: test weeks {day_text(window.weeks[0])} .. {day_text(window.weeks[-1])}, "
        f"{len(window.weeks)} weeks, {window.rows} rows",
        COLUMNS_LINE,
    ]
    for c in window.comparisons:
        if c.message:
            lines.append(f"      {c.k}  {c.label}: {c.message}")
            continue
        lines.append(f"      {c.k}  {c.label}")
        lines += [_stretch_line(s) for s in c.stretches]
    return lines


def _weights_text(pairs: tuple[tuple[str, float], ...], labels: dict[str, str]) -> str:
    return "; ".join(f"{labels[name]} {value:+.2f}" for name, value in pairs)


def _wrap(prefix: str, text: str, width: int = 100) -> list[str]:
    import textwrap

    indent = " " * len(prefix)
    return textwrap.wrap(text, width, initial_indent=prefix, subsequent_indent=indent)


def _weight_lines(result: TargetResult) -> list[str]:
    if result.weights is None:
        return [f"    Weights: {TOO_FEW}"]
    w = result.weights
    labels = INPUT_LABELS if result.target.key == RATING.key else T2_INPUT_LABELS
    lines = [
        f"    Weights, {result.target.unit} per one standard deviation of each input, fitted on "
        f"{w.rows} {result.target.rows_name} up to {day_text(w.through)}:"
    ]
    lines += _wrap("      without food: ", _weights_text(w.without_food, labels))
    if w.with_food is None:
        lines.append(f"      with food:    {w.with_food_message}")
    else:
        lines += _wrap("      with food:    ", _weights_text(w.with_food, labels))
    return lines


def render_report(report: Report) -> str:
    """The report as text, for `coach model compare`."""
    lines = list(report.header)
    for result in report.targets:
        lines += ["", f"{result.target.code}  {result.target.title}"]
        if result.message:
            lines.append(f"    {result.message}")
        for window in result.windows:
            lines += _window_lines(window)
        if result.food_line:
            lines.append(f"    {result.food_line}")
        lines += _weight_lines(result)
    lines += ["", *report.footer]
    return "\n".join(lines) + "\n"
