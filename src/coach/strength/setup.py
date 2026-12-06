"""`coach strength setup` (M15 scope 2): a proposed `lifts.csv` for you to confirm or edit.

The rules file's template gives the week: sessions and their slots (tier, and for the setup,
name patterns that suggest a lift). The setup searches the whole MacroFactor history: lifts
done in the last 12 weeks come first (most days first), then older ones (most days first), so a
slot is filled even when its lift was last done months ago. Slots with name patterns are filled
before slots without them (tier 1, then 2, then 3), so an open tier-3 slot never takes the lift
a named slot needs. Each lift goes in one session only. Regions and bodyweight lifts come from
`exercise_regions.csv` (D50).

Starting estimates take the higher of two readings from the last 12 weeks, each turned by the
common Epley formula into a weight for the target reps with two left (the easy letter) and
rounded down to the lift's step (from the gaps between the working weights used): the last
working set with reps in reserve (its reps to the limit), and the best set of the last day the
lift was done counted as done to the limit (a floor: an unrated set had at least those reps in
it). It is the app's judgement, marked as an estimate until a rated RM replaces it (J8), and a
weight entered in a session replaces it at once. A lift not done in the last 12 weeks, or a
bodyweight lift, gets no estimate, and the first session finds the RM.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import date, timedelta

import pandas as pd

from coach.features.config import WORKING_SET_TYPES
from coach.features.exercises import region_from_name
from coach.strength.planner import floor_to
from coach.strength.rules_file import LIFT_COLUMNS, Lift

RECENT_WEEKS = 12
RESERVE_FOR_ESTIMATE = 2  # the easy letter's reps left, for the starting weight
DEFAULT_STEP_KG = 2.5


def epley_weight(kg: float, reps_to_limit: float, target_to_limit: float) -> float:
    """The weight for `target_to_limit` reps to the limit, from one set's reps to the limit."""
    one = kg * (1 + reps_to_limit / 30)
    return one / (1 + target_to_limit / 30)


def _step(weights: pd.Series) -> float:
    """The lift's step from the working weights used: the smallest gap between neighbouring
    weights that occurs at least twice (or the smallest gap when none repeats), kept between 1
    and 10 kg; 2.5 without two weights. One odd weight then does not set the step. A stack in
    10 lb steps logged in whole kilograms (gaps of 4 and 5) gives 4: check such a step by hand."""
    values = sorted({round(float(w), 3) for w in weights.dropna() if w > 0})
    gaps = [round(b - a, 3) for a, b in zip(values, values[1:], strict=False) if b - a >= 0.999]
    if not gaps:
        return DEFAULT_STEP_KG
    repeated = [g for g in set(gaps) if gaps.count(g) >= 2]
    return min(max(min(repeated or gaps), 1.0), 10.0)


def _matches(name: str, patterns: tuple[str, ...]) -> bool:
    return any(re.search(re.escape(p), name, re.IGNORECASE) for p in patterns)


def _working(sets: pd.DataFrame) -> pd.DataFrame:
    return sets[sets["set_type"].isin(WORKING_SET_TYPES) & sets["reps"].notna()]


def candidates(sets: pd.DataFrame | None, today: date, weeks: int = RECENT_WEEKS) -> pd.DataFrame:
    """Per exercise in the whole history: the days done in the last weeks, the days done in all
    and the last date. Lifts done lately come first, then the most days, then the latest."""
    columns = ["exercise", "recent_days", "days", "last"]
    if sets is None or sets.empty:
        return pd.DataFrame(columns=columns)
    working = _working(sets)
    if working.empty:
        return pd.DataFrame(columns=columns)
    day = working["date"].dt.normalize()
    since = pd.Timestamp(today - timedelta(weeks=weeks))
    grouped = (
        working.assign(day=day, recent=day.where(day >= since))
        .groupby("exercise")
        .agg(recent_days=("recent", "nunique"), days=("day", "nunique"), last=("date", "max"))
        .reset_index()
        .sort_values(
            ["recent_days", "days", "last", "exercise"], ascending=[False, False, False, True]
        )
    )
    return grouped.reset_index(drop=True)[columns]


def estimate(
    sets: pd.DataFrame | None,
    exercise: str,
    target_reps: int,
    step: float,
    today: date,
    *,
    bodyweight: bool = False,
    weeks: int = RECENT_WEEKS,
):
    """(weight, note): the higher of the last rated set in the last weeks and the last day's
    best set counted as done to the limit; (None, note) when the lift was not done in them."""
    if sets is None:
        return None, "no MacroFactor history"
    if bodyweight:
        return None, "a bodyweight lift: the first session finds the added load"
    rows = _working(sets)
    rows = rows[(rows["exercise"] == exercise) & (rows["weight_kg"].fillna(0) > 0)]
    if rows.empty:
        return None, "no MacroFactor set with a weight"
    days = rows["date"].dt.normalize()
    last_day = days.max()
    if last_day < pd.Timestamp(today - timedelta(weeks=weeks)):
        return None, f"last done {last_day.date().isoformat()}: the first session finds the RM"
    recent = rows[days >= pd.Timestamp(today - timedelta(weeks=weeks))]
    readings = []  # (set, its reps to the limit, how it was read); the rated one first
    rated = recent[recent["rir"].notna()].sort_values(["date", "workout_index", "set_index"])
    if not rated.empty:
        chosen = rated.iloc[-1]
        readings.append(
            (
                chosen,
                float(chosen["reps"]) + float(chosen["rir"]),
                f", {int(chosen['rir'])} in reserve",
            )
        )
    day = rows[days == last_day].sort_values(["workout_index", "set_index"])
    best = day.iloc[int((day["weight_kg"] * (1 + day["reps"] / 30)).to_numpy().argmax())]
    readings.append((best, float(best["reps"]), ", counted as done to the limit (a floor)"))
    found = []
    for chosen, to_limit, how in readings:
        kg, reps = float(chosen["weight_kg"]), int(chosen["reps"])
        weight = epley_weight(kg, to_limit, target_reps + RESERVE_FOR_ESTIMATE)
        on = pd.Timestamp(chosen["date"]).date().isoformat()
        found.append(
            (max(0.0, floor_to(weight, step)), f"estimate from {on}: {kg:g} kg x {reps}{how}")
        )
    return max(found, key=lambda reading: reading[0])  # a tie keeps the rated reading


def _fill_order(slots) -> list[int]:
    """Slots with name patterns first (tier 1, 2, then 3), then the open ones; else as listed."""
    return sorted(range(len(slots)), key=lambda i: (not slots[i].names, slots[i].tier, i))


def propose(
    week,
    sets: pd.DataFrame | None,
    regions: pd.DataFrame | None,
    today: date,
) -> tuple[list[Lift], list[str]]:
    """The proposed lifts and notes on slots left empty. `week`: anything with the rules file's
    template slots (`.slots`), so the setup runs before the tables are typed."""
    ranked = list(candidates(sets, today)["exercise"])
    region_of = {}
    bodyweight_of = {}
    if regions is not None and not regions.empty:
        for row in regions.itertuples(index=False):
            region_of[row.exercise] = row.region if isinstance(row.region, str) else None
            bodyweight_of[row.exercise] = (
                bool(row.calisthenics) if pd.notna(row.calisthenics) else False
            )
    slots = list(week.slots)
    picked: dict[int, str] = {}
    for i in _fill_order(slots):
        pool = [e for e in ranked if e not in picked.values()]
        if slots[i].names:
            pool = [e for e in pool if _matches(e, slots[i].names)]
        if pool:
            picked[i] = pool[0]
    lifts, notes = [], []
    order: dict[str, int] = {}
    for i, slot in enumerate(slots):
        if i not in picked:
            notes.append(
                f"session {slot.session}: no lift from your history for a tier-{slot.tier} slot"
            )
            continue
        exercise = picked[i]
        order[slot.session] = order.get(slot.session, 0) + 1
        mine = _working(sets) if sets is not None else None
        step = (
            _step(mine.loc[mine["exercise"] == exercise, "weight_kg"])
            if mine is not None
            else DEFAULT_STEP_KG
        )
        reps = slot.reps if slot.tier < 3 else slot.range[1]
        bodyweight = bodyweight_of.get(exercise, False)
        weight, note = estimate(sets, exercise, reps, step, today, bodyweight=bodyweight)
        region = region_of.get(exercise) or region_from_name(exercise) or "other"
        lifts.append(
            Lift(
                lift=exercise[:60],
                tier=slot.tier,
                session=slot.session,
                order=order[slot.session],
                increment_kg=step,
                region=region if region in ("lower", "upper", "other") else "other",
                bodyweight=bodyweight,
                rm_reps=slot.reps if slot.tier < 3 else None,
                range_from=slot.range[0] if slot.tier == 3 else None,
                range_to=slot.range[1] if slot.tier == 3 else None,
                estimate_kg=weight,
                estimate_note=note,
                warm_up=None,
                sets=slot.sets if slot.tier == 3 else None,
            )
        )
    return lifts, notes


def lifts_csv(lifts: list[Lift]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(LIFT_COLUMNS)
    for lift in lifts:
        values = lift.as_dict()
        row = []
        for column in LIFT_COLUMNS:
            value = values.get(column)
            if isinstance(value, bool):
                value = "yes" if value else "no"
            elif isinstance(value, float):
                value = f"{value:g}"
            row.append("" if value is None else value)
        writer.writerow(row)
    return out.getvalue()
