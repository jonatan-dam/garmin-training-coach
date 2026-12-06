"""`coach referee`: history, replay and review (M9 scope items 8 and 13, D64).

All three read the record and the processed tables. They describe what happened and claim no
causes: the reviews are how the user judges, as data and experience grow, whether the balance is
right, and the replay shows what a settings change would have done before it is made.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta

import pandas as pd

from coach.analysis import views
from coach.analysis.views import Tables
from coach.evaluate import referee as evaluation
from coach.features.config import WORKING_SET_TYPES
from coach.recommend import rules
from coach.recommend.card import make_plan, resolve
from coach.recommend.settings import RefereeSettings, with_changes
from coach.recommend.store import RefereeStore, referee_table
from coach.recommend.texts import OUTCOME_WORDS, date_text, day_text, metres_text

RUNNING_WORDS = OUTCOME_WORDS
YESTERDAY_WORDS = {
    "too_light": "too light",
    "about_right": "about right",
    "too_much": "too much",
    "no_training": "no training",
}
FELT_TEXTS = evaluation.option_texts("yesterday_training")
VS_CARD_TEXTS = evaluation.option_texts("yesterday_vs_card")
CAUSE_WORDS = {
    "phase": "Garmin's phase",
    "running_up": "running up",
    "watch": "watch",
    "check_ins": "check-in stretch",
    "check_in": "the day's answers",
    "injury": "injury limits strength",
}


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


# --- facts from the tables, for the reports ---------------------------------------------------


def swaps(tables: Tables, settings: RefereeSettings) -> pd.DataFrame:
    """Runs done with one of the generic workouts (scope item 5): date, workout."""
    return views.referee_swaps(tables, settings.easy_workout, settings.hills_workout)


def climb_by_week(tables: Tables) -> dict[date, float]:
    return {day.date(): float(total) for day, total in views.climb_by_week(tables).items()}


def sets_by_week(tables: Tables) -> dict[date, tuple[float, float | None]]:
    """Working sets done (MacroFactor) and the median sets per exercise per workout, by week."""
    sets = tables.get("mf_sets")
    if sets is None:
        return {}
    working = sets[sets["set_type"].isin(WORKING_SET_TYPES)]
    per_exercise = working.groupby(["date", "workout_index", "exercise"]).size().reset_index()
    per_exercise["week"] = per_exercise["date"].dt.date.map(monday)
    out = {}
    for week, part in per_exercise.groupby("week"):
        out[week] = (float(part[0].sum()), float(part[0].median()))
    return out


# --- history ----------------------------------------------------------------------------------


def _week_rows(table: pd.DataFrame, start: date, end: date) -> pd.DataFrame:
    days = table["date"].dt.date
    return table[(days >= start) & (days <= end)]


def history_text(
    store: RefereeStore, tables: Tables, settings: RefereeSettings, weeks: int, today: date
) -> str:
    """`coach referee`: the last weeks, one line each."""
    table = referee_table(store)
    if table.empty:
        return "No referee cards yet. `coach today` makes one."
    swapped = swaps(tables, settings)
    climbs = climb_by_week(tables)
    lines = [
        f"Referee, the last {weeks} weeks (Monday to Sunday; for each day, the card that counts).",
        "week     phase      cards  check-ins  changed  strength steps (median, none)  "
        "climb, m of target  swaps",
    ]
    first_week = monday(today) - timedelta(weeks=weeks - 1)
    for number in range(weeks):
        start = first_week + timedelta(weeks=number)
        part = _week_rows(table, start, start + timedelta(days=6))
        if part.empty:
            lines.append(f"{date_text(start):<8} no cards")
            continue
        phases = ", ".join(dict.fromkeys(part["phase"].dropna()))
        steps = part.loc[~part["strength_none"].astype(bool), "strength_steps"].dropna()
        median = f"{steps.median():g}" if len(steps) else "-"
        strength = f"{median}, none {int(part['strength_none'].sum())}"
        target = part["climb_target_m"].dropna()
        climb = metres_text(climbs.get(start, 0.0))
        climb += f" of {metres_text(target.iloc[-1])}" if len(target) else ", no target"
        days = swapped["date"].dt.date if len(swapped) else pd.Series(dtype="object")
        week_swaps = swapped[(days >= start) & (days <= start + timedelta(days=6))]
        swap_text = ", ".join(f"{n} {w}" for w, n in Counter(week_swaps["workout"]).items()) or "-"
        lines.append(
            f"{date_text(start):<8} {phases:<10} {len(part):>5}  {int(part['check_in'].sum()):>9}  "
            f"{int(part['changed'].sum()):>7}  {strength:<31}  {climb:<19}  {swap_text}"
        )
    return "\n".join(lines)


# --- replay -----------------------------------------------------------------------------------


def _without_footer(resolved: dict) -> dict:
    """The card's lines without its footer: a changed footer alone is no difference (M12's
    note, section 9), so stored cards still reproduce after the footer's wording changed."""
    return {key: value for key, value in resolved.items() if key != "footer"}


def _difference(old: dict, new: dict) -> list[str]:
    old, new = _without_footer(old), _without_footer(new)
    out = []
    if old["running"]["text"] != new["running"]["text"]:
        out.append(f"  running:  {old['running']['text']}\n        →   {new['running']['text']}")
    if (
        old["strength"]["text"] != new["strength"]["text"]
        or old["strength"]["parts"] != (new["strength"]["parts"])
    ):
        out.append(f"  strength: {old['strength']['text']}\n        →   {new['strength']['text']}")
    if old["climbing"] != new["climbing"]:
        out.append(f"  climbing: {old['climbing']}\n        →   {new['climbing']}")
    if old != new and not out:
        out.append("  other lines differ (notes or heads-up)")
    return out


def _first_lower(text: str) -> str:
    return text[:1].lower() + text[1:]


def next_day_text(answers: evaluation.NextDay | None) -> str:
    """M12's note, section 9: the next morning's answers, as given that morning."""
    if answers is None:
        return "next day: missing or late"
    felt = FELT_TEXTS.get(answers.felt) if answers.felt else None
    vs_card = VS_CARD_TEXTS.get(answers.vs_card) if answers.vs_card else None
    felt_part = f"felt {_first_lower(felt)}" if felt else "no answer to how it felt"
    card_part = _first_lower(vs_card) if vs_card else "no answer compared with the card"
    return f"next day: {felt_part}; {card_part}"


DIRECTIONS = ("lighter", "heavier", "mixed")


def _direction_count(found: dict) -> str:
    """The replay's count (section 9): by direction, on training days done as the card said."""
    parts = []
    for name in DIRECTIONS:
        felt = found[name]
        parts.append(
            f"{name} on {sum(felt.values())} (too much {felt['too_much']}, about right "
            f"{felt['about_right']}, too light {felt['too_light']})"
        )
    parts.append(f"other lines only on {found['other lines only']}")
    return (
        "Beside your next-day answers, on training days done as the card said: "
        + ", ".join(parts)
        + f". The other {found['rest']} differing days were not training days done as the card "
        "said, or lack an answer."
    )


def replay_text(
    store: RefereeStore, changes: dict, weeks: int, today: date, tables: Tables | None = None
) -> str:
    """Recompute the cards of the last weeks from their stored facts, with their own settings
    plus `changes`, and list the days that would have differed, each with its next-day answers
    (M12, D83). The count compares directions only: no verdict."""
    start = today - timedelta(weeks=weeks)
    records = {
        d: r for d, r in store.of_record().items() if start <= date.fromisoformat(d) <= today
    }
    if not records:
        return f"No referee cards in the last {weeks} weeks."
    journal = tables.get("journal_morning") if tables is not None else None
    answers = evaluation.next_day_answers(journal)
    described = ", ".join(f"{k}={v}" for k, v in changes.items()) or "their own settings"
    lines, differing, other_version = [], 0, 0
    counted = {name: dict.fromkeys(evaluation.FELT, 0) for name in DIRECTIONS}
    counted["other lines only"], counted["rest"] = 0, 0
    for day, record in records.items():
        card = record.card
        # A card is replayed under the rules its facts call for (2 before the strength
        # planner's switch, 3 from it); one stored under any other version is skipped.
        if card.rules_version != rules.rules_version(card.facts):
            other_version += 1
            continue
        settings = with_changes(RefereeSettings.from_dict(card.settings), changes)
        new = resolve(make_plan(card.facts, settings), record.check_in)
        found = _difference(record.resolved, new)
        if found:
            differing += 1
            card_day = date.fromisoformat(day)
            next_day = answers.get(card_day)
            lines.append(day_text(card_day))
            lines.extend(found)
            lines.append(f"  {next_day_text(next_day)}")
            done = (
                next_day is not None
                and next_day.felt in evaluation.TRAINING_FELT
                and next_day.vs_card == "as_said"
            )
            way = evaluation.direction(record.resolved, new, card.rules_version)
            if not done:
                counted["rest"] += 1
            elif way == "other lines only":
                counted[way] += 1
            else:
                counted[way][next_day.felt] += 1
    head = f"Replay of {len(records)} days since {date_text(start)} with {described}: "
    if not changes:
        head += "all stored cards reproduced." if not differing else f"{differing} differ."
    else:
        head += f"{differing} day{'' if differing == 1 else 's'} would differ."
    if other_version:
        head += f" {other_version} made with another rules version were skipped."
    return "\n".join([head, *lines, _direction_count(counted), evaluation.REPLAY_LAST])


# --- review -----------------------------------------------------------------------------------


def _counts(values, words: dict) -> str:
    counted = Counter(v for v in values if v is not None)
    parts = [f"{words.get(k, k)} {n}" for k, n in sorted(counted.items(), key=lambda kv: -kv[1])]
    return ", ".join(parts) or "none"


def _strength_lines(part: pd.DataFrame) -> list[str]:
    """The strength line by rules version: M9's steps (sets fewer than MacroFactor plans) before
    the strength planner's switch, the planner's rungs from it (D106)."""
    planner = (part["rules_version"].fillna(0) >= rules.PLANNER_FROM).to_numpy(dtype=bool)
    before, after = part[~planner], part[planner]
    lines = []
    if len(before) or not len(after):
        none = int(before["strength_none"].sum())
        shown = ~before["strength_none"].astype(bool)
        steps = before.loc[shown, "strength_steps"].dropna().astype(int)
        words = {0: "as MacroFactor plans", 1: "1 step"}
        levels = _counts([words.get(s, f"{s} steps") for s in steps], {})
        head = "Strength, before the planner's switch" if len(after) else "Strength"
        lines.append(f"{head}: {levels}, none {none}.")
    if len(after):
        none = int(after["strength_none"].sum())
        rungs = after.loc[~after["strength_none"].astype(bool), "strength_rung"].dropna()
        levels = _counts([f"rung {int(r)}" for r in rungs], {"rung 0": "rung 0, as planned"})
        head = "Strength, the planner's rungs" + (" from its switch" if len(before) else "")
        lines.append(f"{head}: {levels}, none {none}.")
    return lines


def review_text(
    store: RefereeStore, tables: Tables, settings: RefereeSettings, start: date, end: date
) -> str:
    """A descriptive review of a period (D64): how often each cause fired, the steps given, the
    swaps taken, the new check-in question's answers, and the check-in and watch trends."""
    table = referee_table(store)
    part = _week_rows(table, start, end) if len(table) else table
    days = (end - start).days + 1
    lines = [
        f"Referee review, {day_text(start)} .. {day_text(end)} ({days} days). It counts what "
        "happened and claims no causes.",
    ]
    if part.empty:
        lines.append("No cards in this period.")
        return "\n".join(lines)
    lines.append(
        f"Cards: {len(part)} days with a card, {int(part['check_in'].sum())} with a check-in."
    )
    lines.append(f"Running: {_counts(part['running_outcome'], RUNNING_WORDS)}.")
    lines += _strength_lines(part)
    causes = [c for value in part["causes"].dropna() for c in value.split(",")]
    lines.append(f"Causes that added steps (days): {_counts(causes, CAUSE_WORDS)}.")
    changed = int(part["changed"].sum())
    planner = bool((part["rules_version"].fillna(0) >= rules.PLANNER_FROM).any())
    plans = (
        "Garmin's plan or the planned strength session"
        if planner
        else ("Garmin's or MacroFactor's plan")
    )
    lines.append(f"Changed {plans} on {changed} of {len(part)} days.")
    hills = int(part["hill_suggestion"].sum())
    lines.append(f"Climbing: a hill suggestion on {hills} days.")
    swapped = swaps(tables, settings)
    if len(swapped):
        in_period = swapped[(swapped["date"].dt.date >= start) & (swapped["date"].dt.date <= end)]
        swapped = in_period
    lines.append(f"Swaps (runs with the generic workouts): {_counts(swapped['workout'], {})}.")
    answered = part["yesterday_training"].dropna()
    lines.append(
        f"Yesterday's training felt: {_counts(answered, YESTERDAY_WORDS)} "
        f"(of {len(answered)} answers)."
    )
    lines += compared_with_card_lines(tables, part["date"].dt.date)
    lines += _trends(tables, start, end)
    planned = part[part["rules_version"].fillna(0) >= rules.PLANNER_FROM]
    switch = planned["date"].min().date() if len(planned) else None
    lines += _sets(tables, start, end, switch)
    notes = [n for n in store.notes() if start <= pd.Timestamp(n["noted_at"]).date() <= end]
    for note in notes:
        lines.append(
            f"Settings note, {date_text(pd.Timestamp(note['noted_at']).date())}: {note['text']}"
        )
    return "\n".join(lines)


def compared_with_card_lines(tables: Tables, card_dates) -> list[str]:
    """M12's note, section 12: count 1 for the review's card dates, from the next-day answers as
    given. Counts only, no reading."""
    answers = evaluation.next_day_answers(tables.get("journal_morning"))
    by_card = {key: [0, 0, 0] for key in evaluation.VS_CARD_ROWS}
    training = 0
    for day in card_dates:
        found = answers.get(day)
        if found is None or found.felt not in evaluation.TRAINING_FELT:
            continue
        training += 1
        key = found.vs_card if found.vs_card in evaluation.VS_CARD else evaluation.NO_ANSWER
        by_card[key][evaluation.FELT.index(found.felt)] += 1
    if not training:
        return ["Compared with the card: no training day with next-day answers as given."]
    return [
        f"Training days by what you did compared with the card ({training} with next-day answers "
        "as given; counts only):",
        *evaluation.vs_card_table(by_card, indent="  "),
    ]


def _trends(tables: Tables, start: date, end: date) -> list[str]:
    lines = []
    morning = tables.get("journal_morning")
    daily = tables.get("daily_recovery")
    weeks = []
    week = monday(start)
    while week <= end:
        weeks.append(week)
        week += timedelta(weeks=1)
    if daily is not None:
        parts = []
        for week in weeks:
            rows = daily[
                (daily["date"].dt.date >= week) & (daily["date"].dt.date <= week + timedelta(6))
            ]
            checked = rows["subjective_level"].dropna()
            past = int((checked == "notable").sum())
            parts.append(f"{date_text(week)} {past}/{len(checked)}")
        lines.append("Check-ins past a cut-off, by week: " + ", ".join(parts) + ".")
    baseline = tables.get("recovery_baseline")
    if baseline is not None:
        parts = []
        for week in weeks:
            rows = baseline[
                (baseline["date"].dt.date >= week)
                & (baseline["date"].dt.date <= week + timedelta(6))
                & baseline["metric"].isin(("hrv_last_night_avg", "rhr_bpm"))
            ]
            sustained = rows[rows["sustained"].fillna(False).astype(bool)]["date"].nunique()
            parts.append(f"{date_text(week)} {sustained}")
        lines.append(
            "Watch: days with the HRV or resting-HR trend sustained, by week: "
            + ", ".join(parts)
            + "."
        )
    if morning is None and daily is None:
        lines.append("No check-ins synced.")
    return lines


def log_sets_by_week(tables: Tables) -> dict[date, tuple[float, float | None]]:
    """Sets logged in the app's main sessions (D103: each a working set) and the median sets per
    lift per session, by week. Micro-sessions are not in it (D109: their own line)."""
    log = tables.get("strength_log")
    if log is None or log.empty:
        return {}
    if "entry_type" in log:
        log = log[~log["entry_type"].eq("micro").fillna(False).astype(bool)]
    per_lift = log.groupby(["date", "entry_id", "lift"]).size().reset_index()
    per_lift["week"] = per_lift["date"].dt.date.map(monday)
    return {
        week: (float(part[0].sum()), float(part[0].median()))
        for week, part in per_lift.groupby("week")
    }


def _sets(tables: Tables, start: date, end: date, switch: date | None = None) -> list[str]:
    """Weekly sets: MacroFactor's before the strength planner's switch, the app's log from the
    week of the switch (D103, the user's answer of 2026-12-05), and the micro-sessions on their
    own line (D109)."""
    from coach.strength.micro import micro_review_lines

    found = sets_by_week(tables)
    first_log = monday(switch) if switch is not None else None
    weeks = [
        w
        for w in sorted(found)
        if monday(start) <= w <= end and (first_log is None or w < first_log)
    ]
    lines = []
    if weeks:
        parts = [
            f"{date_text(w)} {found[w][0]:g} sets, {found[w][1]:g} per exercise" for w in weeks
        ]
        lines.append("Sets done (MacroFactor), by week: " + "; ".join(parts) + ".")
    elif first_log is None or monday(start) < first_log:
        lines.append("Sets done (MacroFactor): no export covers this period.")
    if first_log is not None and end >= first_log:
        logged = log_sets_by_week(tables)
        weeks = [w for w in sorted(logged) if max(monday(start), first_log) <= w <= end]
        if weeks:
            parts = [
                f"{date_text(w)} {logged[w][0]:g} sets, {logged[w][1]:g} per lift" for w in weeks
            ]
            lines.append("Sets done (the app's log), by week: " + "; ".join(parts) + ".")
        else:
            lines.append("Sets done (the app's log): no main session logged in this period.")
    lines += micro_review_lines(
        tables.get("micro_sessions"), tables.get("session_load"), start, end
    )
    return lines
