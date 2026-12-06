"""The food-and-recovery review, version 1 (M10, D69): `coach nutrition review` and the
dashboard's tables, from one function.

Every rule here is fixed in `docs/preregistration/m10.md`, section 6, written before anything
compared food with recovery. They are constants, not settings; a change is a new version of the
note, with a date and a reason. Layout is free, the figures and the fixed texts are not.

It is read-only: it reads `daily_nutrition`, `recovery_baseline`, `daily_load` and
`nutrition_export_changes`, plus the `[recovery]` setting `baseline_days`. It writes nothing,
feeds no model and never reaches the phone or the referee's card. Pandas and numpy only.

What it shows is observational: food and recovery seen together in this data, never what one
does to the other. A lead from it is not evidence; M11's comparison, fixed in advance, is the test.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal

import numpy as np
import pandas as pd

from coach.analysis.deviations import FOOTER
from coach.analysis.views import energy_balance_weeks, monday_of

REVIEW_VERSION = 1

USABLE_STATUSES = ("complete", "fasting")  # section 1
HRV, RHR = "hrv_last_night_avg", "rhr_bpm"
OUTCOME_LABELS = {HRV: "HRV", RHR: "Resting HR"}
KIND_LABELS = {
    HRV: {"weekend": "weekend nights", "other": "other nights"},
    RHR: {"weekend": "weekend days", "other": "other days"},
}
# Section 7: the 10 comparisons, (k, question, outcome, kind of night).
COMPARISONS = (
    (1, "E1", HRV, "weekend"),
    (2, "E1", HRV, "other"),
    (3, "E1", RHR, "weekend"),
    (4, "E1", RHR, "other"),
    (5, "E2", HRV, "weekend"),
    (6, "E2", HRV, "other"),
    (7, "E2", RHR, "weekend"),
    (8, "E2", RHR, "other"),
    (9, "E3", HRV, None),
    (10, "E3", RHR, None),
)
TITLES = {
    "E1": "Nights after a day without a food log, against nights after a logged day",
    "E2": "Nights after alcohol was logged, against nights after none was logged",
    "E3": "Weeks by intake against MacroFactor's estimate, and the week after",
}
GROUP_LABELS = {
    "E1": ("without a log", "logged"),
    "E2": ("alcohol", "none"),
    "E3": ("furthest below", "furthest above"),
}
THIRD_LABELS = ("furthest below", "middle", "furthest above")

# Sections 6.4-6.7.
OUTCOME_WEEK_MIN_SCORES = 5
LOAD_WEEK_MIN_DAYS = 6  # D34
MIN_GROUP = 10  # E1, E2: observations per group
MIN_THIRD = 8  # E3: pairs in thirds 0 and 2
BLOCK_DAYS = 28  # E3's resampling unit: 4 consecutive weeks
RESAMPLES = 2000
SEED = 20261107  # resample k uses SEED + k
MAX_DROPPED = 100
PERCENTILES = (5, 95)
DIFFERENCE_AT_LEAST = 0.5

DIFFERENCE = "a difference in this data"
NO_CLEAR = "no clear difference"
TOO_FEW = "too few"
NOT_BUILT = "run `coach rebuild`"  # tables built before M10 have no alcohol column

NOT_IMPORTED = (
    "No food log imported. Export it from MacroFactor and run `coach import-macrofactor`."
)
NO_ALCOHOL_COLUMN = (
    "The food table was built before alcohol was imported: run `coach rebuild` for this question."
)
ERA_NAMES = {"instinct": "Instinct", "fenix": "Fenix", "other": "another watch"}


@dataclass(frozen=True)
class Third:
    pairs: int
    lowest: float | None  # the weekly figure, whole kcal a day
    highest: float | None
    median: float | None  # the median outcome value, one decimal
    load: float | None  # the median weekly TRIMP of the outcome weeks


@dataclass(frozen=True)
class Comparison:
    k: int
    question: str
    outcome: str
    kind: str | None
    label: str
    counts: tuple[int, int]  # nights or days per group (E1, E2); pairs in thirds 0 and 2 (E3)
    verdict: str
    medians: tuple[float | None, float | None] = (None, None)
    difference: float | None = None
    low: float | None = None
    high: float | None = None
    units: int = 0  # distinct weeks (E1, E2) or blocks of 4 weeks (E3)
    dropped: int = 0
    thirds: tuple[Third, ...] = ()


@dataclass(frozen=True)
class Section:
    question: str
    title: str
    comparisons: list[Comparison]
    lines: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Review:
    version: int
    imported: bool
    header: list[str]
    sections: list[Section]
    footer: list[str]


# --- rounding and dates -------------------------------------------------------------------------


def round_half_away(value, places: int = 1) -> float | None:
    """Rounded to `places` decimals, halves away from zero, and -0.0 shown as 0.0 (6.7)."""
    if value is None or pd.isna(value):
        return None
    step = Decimal(1).scaleb(-places)
    return float(Decimal(repr(float(value))).quantize(step, rounding=ROUND_HALF_UP)) + 0.0


def _day(day) -> str:
    day = pd.Timestamp(day)
    return f"{day.day} {day:%b %Y}"


def _number(value, places: int = 1) -> str:
    return "-" if value is None else f"{value:.{places}f}"


# --- outcomes -------------------------------------------------------------------------------------


def _scores(baseline: pd.DataFrame | None, metric: str) -> pd.DataFrame:
    """Scored dates of one outcome (6.1): a null score is no outcome, partial days have none."""
    if baseline is None or baseline.empty:
        return pd.DataFrame({"date": pd.DatetimeIndex([]), "score": [], "device_era": []})
    part = baseline[(baseline["metric"] == metric) & baseline["score"].notna()]
    part = part[~part["partial"].fillna(False).astype(bool)]
    part = part.drop_duplicates("date", keep="last")
    return part[["date", "score", "device_era"]].reset_index(drop=True)


def _kind(dates: pd.Series) -> pd.Series:
    """Weekend: a Saturday or Sunday outcome date, as M7's `weekend_night`."""
    return pd.Series(np.where(dates.dt.day_of_week >= 5, "weekend", "other"), index=dates.index)


# --- the range: resampling whole weeks (6.6) ------------------------------------------------------


def _resampled(
    k: int, units: np.ndarray, groups: np.ndarray, values: np.ndarray
) -> tuple[np.ndarray, int, int]:
    """(kept differences, dropped resamples, distinct units). `groups` is 0 or 1 per value; the
    difference is the median of group 0 minus the median of group 1."""
    keys, index = np.unique(units, return_inverse=True)  # units in ascending order
    m = len(keys)
    rng = np.random.default_rng(SEED + k)
    first, second = groups == 0, groups == 1
    kept, dropped = [], 0
    for _ in range(RESAMPLES):
        draws = np.bincount(rng.integers(0, m, size=m), minlength=m)
        a = np.repeat(values[first], draws[index[first]])
        b = np.repeat(values[second], draws[index[second]])
        if len(a) == 0 or len(b) == 0:
            dropped += 1
            continue
        kept.append(float(np.median(a) - np.median(b)))
    return np.asarray(kept), dropped, m


def _verdict(difference: float | None, low: float | None, high: float | None) -> str:
    """6.7, on the rounded values."""
    if difference is None or low is None or high is None:
        return TOO_FEW
    if abs(difference) >= DIFFERENCE_AT_LEAST and (low > 0 or high < 0):
        return DIFFERENCE
    return NO_CLEAR


def _compare(
    k: int, question: str, outcome: str, kind: str | None, obs: pd.DataFrame, minimum: int
) -> Comparison:
    """`obs`: one row per observation or pair with `group` (0 or 1, others ignored), `value`
    and `unit`. Medians, difference and range, or "too few" with only the counts."""
    label = OUTCOME_LABELS[outcome] + (
        f", {KIND_LABELS[outcome][kind]}" if kind else ", week after"
    )
    a, b = obs[obs["group"] == 0], obs[obs["group"] == 1]
    counts = (len(a), len(b))
    if min(counts) < minimum:
        return Comparison(k, question, outcome, kind, label, counts, TOO_FEW)
    kept, dropped, units = _resampled(
        k, obs["unit"].to_numpy(), obs["group"].to_numpy(), obs["value"].to_numpy(dtype=float)
    )
    medians = (
        round_half_away(float(np.median(a["value"]))),
        round_half_away(float(np.median(b["value"]))),
    )
    difference = round_half_away(float(np.median(a["value"]) - np.median(b["value"])))
    if dropped > MAX_DROPPED or len(kept) == 0:
        return Comparison(
            k, question, outcome, kind, label, counts, TOO_FEW, units=units, dropped=dropped
        )
    low, high = (round_half_away(v) for v in np.percentile(kept, PERCENTILES))
    return Comparison(
        k,
        question,
        outcome,
        kind,
        label,
        counts,
        _verdict(difference, low, high),
        medians,
        difference,
        low,
        high,
        units,
        dropped,
    )


# --- E1 and E2: the night after a food day (6.2, 6.3) ---------------------------------------------


def _nights(food: pd.DataFrame, scores: pd.DataFrame) -> pd.DataFrame:
    """Each food date D (with its `group`) whose outcome date D+1 has a score."""
    outcome_date = food["date"] + pd.Timedelta(days=1)
    by_date = scores.set_index("date")["score"]
    found = food.assign(outcome_date=outcome_date, value=by_date.reindex(outcome_date).to_numpy())
    found = found[found["value"].notna()].copy()
    found["kind"] = _kind(found["outcome_date"])
    found["unit"] = monday_of(found["outcome_date"]).to_numpy()
    return found


def _e1_food(daily: pd.DataFrame, period: pd.DataFrame) -> pd.DataFrame:
    """Unlogged (0) against usable (1); partial days left out, and dates after the last logged
    day are not unlogged (the log may have paused or not been exported yet)."""
    last_logged = daily.loc[daily["log_status"] != "missing", "date"].max()
    missing = period["log_status"].eq("missing").fillna(False).astype(bool)
    unlogged = missing & (period["date"] <= last_logged)
    logged = period["log_status"].isin(USABLE_STATUSES)
    group = pd.Series(np.select([unlogged, logged], [0, 1], -1), index=period.index)
    return period[["date"]].assign(group=group)[group >= 0]


def _e2_food(period: pd.DataFrame) -> pd.DataFrame:
    """Usable days: alcohol logged (0) against none logged (1)."""
    usable = period[period["log_status"].isin(USABLE_STATUSES) & period["alcohol_g"].notna()]
    return usable[["date"]].assign(group=np.where(usable["alcohol_g"] > 0, 0, 1))


def _night_comparisons(
    question: str, food: pd.DataFrame | None, baseline: pd.DataFrame | None
) -> list[Comparison]:
    found = []
    for k, q, outcome, kind in COMPARISONS:
        if q != question:
            continue
        if food is None:
            label = f"{OUTCOME_LABELS[outcome]}, {KIND_LABELS[outcome][kind]}"
            found.append(Comparison(k, q, outcome, kind, label, (0, 0), NOT_BUILT))
            continue
        nights = _nights(food, _scores(baseline, outcome))
        found.append(_compare(k, q, outcome, kind, nights[nights["kind"] == kind], MIN_GROUP))
    return found


def _quick_added_line(period: pd.DataFrame) -> str:
    """6.3: how often alcohol days and other days had quick-added calories."""
    usable = period[
        period["log_status"].isin(USABLE_STATUSES)
        & period["macros_complete"].notna()
        & period["alcohol_g"].notna()
    ]
    quick = ~usable["macros_complete"].astype(bool)
    alcohol = usable["alcohol_g"] > 0

    def share(mask: pd.Series) -> str:
        if not mask.any():
            return "-"
        return f"{round_half_away(100 * quick[mask].mean(), 0):.0f}"

    return (
        f"On {share(alcohol)} % of the alcohol days some calories were quick-added, against "
        f"{share(~alcohol)} % of the other days: the alcohol cannot be separated from the rest "
        "of those days."
    )


# --- E3: weeks by intake against MacroFactor's estimate (6.4) -------------------------------------


def _weekly_load(daily_load: pd.DataFrame | None, monday: pd.Timestamp) -> float | None:
    """The week's summed TRIMP, with at least 6 observed days (D34); else null."""
    if daily_load is None or daily_load.empty:
        return None
    week = daily_load[
        (daily_load["date"] >= monday) & (daily_load["date"] < monday + pd.Timedelta(days=7))
    ]
    if week["observed"].fillna(False).astype(bool).sum() < LOAD_WEEK_MIN_DAYS:
        return None
    total = week["total_trimp"].sum(min_count=1)
    return None if pd.isna(total) else float(total)


def _pairs(
    weeks: pd.DataFrame, scores: pd.DataFrame, daily_load: pd.DataFrame | None
) -> pd.DataFrame:
    """Food weeks with a figure, with the next week's median score (at least 5 scores), in
    thirds by figure then by week, and a block of 4 weeks for resampling."""
    if scores.empty or weeks.empty:
        return pd.DataFrame(columns=["start", "figure", "value", "third", "group", "unit", "load"])
    by_week = scores.assign(week=monday_of(scores["date"])).groupby("week")["score"]
    counts, medians = by_week.count(), by_week.median()
    outcome_week = weeks["start"] + pd.Timedelta(days=7)
    enough = counts.reindex(outcome_week).fillna(0).to_numpy() >= OUTCOME_WEEK_MIN_SCORES
    pairs = weeks.assign(value=medians.reindex(outcome_week).to_numpy())[enough]
    pairs = pairs.rename(columns={"average": "figure"})[["start", "figure", "value"]]
    pairs = pairs.sort_values(["figure", "start"], kind="stable").reset_index(drop=True)
    n = len(pairs)
    pairs["third"] = (3 * np.arange(n)) // n if n else []
    pairs["group"] = pairs["third"].map({0: 0, 1: -1, 2: 1})
    if n:
        first = pairs["start"].min()
        pairs["unit"] = (pairs["start"] - first).dt.days // BLOCK_DAYS
    else:
        pairs["unit"] = []
    pairs["load"] = [
        _weekly_load(daily_load, start + pd.Timedelta(days=7)) for start in pairs["start"]
    ]
    return pairs


def _third(part: pd.DataFrame) -> Third:
    if part.empty:
        return Third(0, None, None, None, None)
    loads = part["load"].dropna()
    return Third(
        len(part),
        round_half_away(part["figure"].min(), 0),
        round_half_away(part["figure"].max(), 0),
        round_half_away(float(np.median(part["value"]))),
        round_half_away(float(np.median(loads)), 0) if len(loads) else None,
    )


def _week_comparisons(
    daily: pd.DataFrame,
    baseline: pd.DataFrame | None,
    daily_load: pd.DataFrame | None,
    start: pd.Timestamp,
    end: pd.Timestamp,
) -> list[Comparison]:
    weeks = energy_balance_weeks(daily)
    weeks = weeks[weeks["average"].notna() & (weeks["start"] >= start) & (weeks["start"] <= end)]
    found = []
    for k, question, outcome, _ in COMPARISONS:
        if question != "E3":
            continue
        pairs = _pairs(weeks, _scores(baseline, outcome), daily_load)
        comparison = _compare(k, question, outcome, None, pairs, MIN_THIRD)
        thirds = tuple(_third(pairs[pairs["third"] == t]) for t in range(3))
        if comparison.verdict == TOO_FEW:  # only the counts
            thirds = tuple(Third(t.pairs, None, None, None, None) for t in thirds)
        found.append(replace(comparison, thirds=thirds))
    return found


# --- the header (6.8) -----------------------------------------------------------------------------


def export_text(changes: pd.DataFrame | None) -> str:
    """The export line, from `nutrition_export_changes` (D70)."""
    if changes is None or changes.empty:
        return "Export comparison not built yet: run `coach rebuild`."
    row = changes.iloc[-1]
    if pd.isna(row["previous_export_ts"]):
        return (
            f"Export of {_day(row['export_ts'])}, the only one: changes to past days cannot be "
            "checked yet."
        )
    return (
        f"Export of {_day(row['export_ts'])} against the one of "
        f"{_day(row['previous_export_ts'])}: of {row['days_compared']} days in both, intake "
        f"changed on {row['kcal_changed']}, status on {row['status_changed']} and MacroFactor's "
        f"estimate on {row['estimate_changed']}. Logged later, by their age at the previous "
        f"export: {row['logged_later_1_2']} days at 1-2 days old, {row['logged_later_3_7']} at "
        f"3-7 and {row['logged_later_8_plus']} at 8 or more."
    )


def _eras(values: pd.Series) -> str:
    names = []
    for era in values.astype("object"):
        name = ERA_NAMES.get(era, "another watch") if isinstance(era, str) else "an unknown watch"
        if name not in names:
            names.append(name)
    if not names:
        return "(no scores)"
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _header(
    daily: pd.DataFrame,
    period: pd.DataFrame,
    baseline: pd.DataFrame | None,
    changes: pd.DataFrame | None,
    start: pd.Timestamp,
    end: pd.Timestamp,
) -> list[str]:
    usable = period["log_status"].isin(USABLE_STATUSES)
    macro_days = period[usable & period["macros_logged"].fillna(False).astype(bool)]
    known = macro_days["macros_complete"].dropna()
    share = (
        f"macros complete on {round_half_away(100 * known.astype(bool).mean(), 0):.0f} % of the "
        "days with macros logged"
        if len(known)
        else "no days with macros logged"
    )
    # Outcome dates the period can reach: D+1 (E1, E2) up to the Sunday after a food week (E3).
    reach_from, reach_to = start + pd.Timedelta(days=1), end + pd.Timedelta(days=13)

    def reached(metric: str) -> pd.DataFrame:
        scores = _scores(baseline, metric)
        return scores[(scores["date"] >= reach_from) & (scores["date"] <= reach_to)]

    hrv, rhr = reached(HRV), reached(RHR)
    hrv_from = _day(hrv["date"].min()) if len(hrv) else "(no scores)"
    return [
        f"Food and recovery, {_day(start)} .. {_day(end)}",
        f"Food log: {int(usable.sum()):,} of {len(period):,} days usable; {share}.",
        export_text(changes),
        f"HRV from {hrv_from}; resting HR from {_eras(rhr.sort_values('date')['device_era'])}.",
        f"note version {REVIEW_VERSION}",
    ]


def footer(baseline_days: int) -> list[str]:
    """6.8, in this order."""
    n = len(COMPARISONS)
    return [
        f"Scores are wobbles from your usual of the {baseline_days} days before; + = worse.",
        f"A difference counts at 0.5 or more, with a range that leaves out 0; of {n} "
        f"comparisons, about {round_half_away(n / 10, 0):.0f} can look like one by chance alone.",
        f"Changes slower than about {round_half_away(baseline_days / 7, 0):.0f} weeks become the "
        "new usual and cannot show here.",
        "MacroFactor's estimate comes from your logged food and weight: it is not independent of "
        "what you ate.",
        FOOTER,
    ]


# --- the review -----------------------------------------------------------------------------------


def food_recovery_review(
    daily_nutrition: pd.DataFrame | None,
    recovery_baseline: pd.DataFrame | None,
    daily_load: pd.DataFrame | None,
    export_changes: pd.DataFrame | None,
    baseline_days: int,
    start=None,
    end=None,
) -> Review:
    """The review as data: header, the three sections with all 10 comparisons, footer. The period
    applies to food dates (E1, E2) and to the Monday of food weeks (E3), both ends included; by
    default the whole food log."""
    if daily_nutrition is None or daily_nutrition.empty:
        return Review(REVIEW_VERSION, False, [NOT_IMPORTED], [], [])
    daily = daily_nutrition.sort_values("date").reset_index(drop=True)
    start = pd.Timestamp(start) if start is not None else daily["date"].min()
    end = pd.Timestamp(end) if end is not None else daily["date"].max()
    period = daily[(daily["date"] >= start) & (daily["date"] <= end)]
    has_alcohol = "alcohol_g" in daily

    e2_lines = [_quick_added_line(period)] if has_alcohol else [NO_ALCOHOL_COLUMN]
    sections = [
        Section(
            "E1", TITLES["E1"], _night_comparisons("E1", _e1_food(daily, period), recovery_baseline)
        ),
        Section(
            "E2",
            TITLES["E2"],
            _night_comparisons("E2", _e2_food(period) if has_alcohol else None, recovery_baseline),
            e2_lines,
        ),
        Section(
            "E3", TITLES["E3"], _week_comparisons(daily, recovery_baseline, daily_load, start, end)
        ),
    ]
    header = _header(daily, period, recovery_baseline, export_changes, start, end)
    return Review(REVIEW_VERSION, True, header, sections, footer(baseline_days))


# --- text and tables ------------------------------------------------------------------------------


def _range_text(comparison: Comparison) -> str:
    if comparison.low is None:
        return "-"
    return f"{comparison.low:.1f} to {comparison.high:.1f}"


def _night_lines(section: Section) -> list[str]:
    a, b = GROUP_LABELS[section.question]
    lines = [f"    {'':26}{a:>14}{b:>9}{'difference':>12}{'90 % range':>15}{'nights or days':>17}"]
    for c in section.comparisons:
        lines.append(
            f"    {c.label:26}{_number(c.medians[0]):>14}{_number(c.medians[1]):>9}"
            f"{_number(c.difference):>12}{_range_text(c):>15}"
            f"{f'{c.counts[0]} / {c.counts[1]}':>17}   {c.verdict}"
        )
    return lines


def _week_lines(section: Section) -> list[str]:
    lines = []
    for c in section.comparisons:
        lines.append(f"    {c.label}: {c.verdict}")
        if c.verdict != TOO_FEW:
            lines.append(
                f"      difference {_number(c.difference)} ({_range_text(c)}), "
                f"{c.counts[0]} / {c.counts[1]} weeks in the outer thirds"
            )
        lines.append(f"      {'':28}" + "".join(f"{label:>20}" for label in THIRD_LABELS))
        rows = {
            "weeks": [str(t.pairs) for t in c.thirds],
            "weekly figure, kcal a day": [_figure_range(t) for t in c.thirds],
            f"{OUTCOME_LABELS[c.outcome]}, week after": [_number(t.median) for t in c.thirds],
            "weekly load (TRIMP)": [_number(t.load, 0) for t in c.thirds],
        }
        for name, cells in rows.items():
            lines.append(f"      {name:28}" + "".join(f"{cell:>20}" for cell in cells))
    return lines


def _figure_range(third: Third) -> str:
    if third.lowest is None:
        return "-"
    return f"{third.lowest:+.0f} to {third.highest:+.0f}"


def render_review(review: Review) -> str:
    """The review as text, for `coach nutrition review`."""
    if not review.imported:
        return "\n".join(review.header)
    lines = [*review.header]
    for section in review.sections:
        lines += ["", f"{section.question}  {section.title}"]
        lines += _week_lines(section) if section.question == "E3" else _night_lines(section)
        lines += [f"    {line}" for line in section.lines]
    lines += ["", *review.footer]
    return "\n".join(lines)


def _difference_text(comparison: Comparison) -> str:
    if comparison.difference is None:
        return "-"
    return f"{comparison.difference:.1f} ({_range_text(comparison)})"


def section_table(section: Section) -> pd.DataFrame:
    """One question as a table of text, for the dashboard."""
    if section.question != "E3":
        a, b = GROUP_LABELS[section.question]
        rows = [
            {
                "Compared": c.label,
                f"Median, {a}": _number(c.medians[0]),
                f"Median, {b}": _number(c.medians[1]),
                "Difference (90 % range)": _difference_text(c),
                "Nights or days": f"{c.counts[0]} / {c.counts[1]}",
                "Reads": c.verdict,
            }
            for c in section.comparisons
        ]
        return pd.DataFrame(rows)
    rows = []
    for c in section.comparisons:
        outcome = OUTCOME_LABELS[c.outcome]
        rows.append(
            {
                "Compared": c.label,
                **{
                    label.capitalize(): _number(t.median)
                    for label, t in zip(THIRD_LABELS, c.thirds, strict=True)
                },
                "Difference (90 % range)": _difference_text(c),
                "Weeks": f"{c.counts[0]} / {c.counts[1]}",
                "Reads": c.verdict,
            }
        )
        for name, cells in (
            (f"{outcome}: weeks", [str(t.pairs) for t in c.thirds]),
            (f"{outcome}: kcal a day vs estimate", [_figure_range(t) for t in c.thirds]),
            (f"{outcome}: load (TRIMP)", [_number(t.load, 0) for t in c.thirds]),
        ):
            rows.append(
                {
                    "Compared": name,
                    **{
                        label.capitalize(): cell
                        for label, cell in zip(THIRD_LABELS, cells, strict=True)
                    },
                }
            )
    return pd.DataFrame(rows).fillna("")
