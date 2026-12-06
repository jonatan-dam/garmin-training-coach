"""The referee's wording (M9 scope item 6, D61): each line names the fact behind it, the amounts
are labelled judgement, and what the app could not see is said.

Wording follows M7 and D47: no causes, never "tired", "fatigued" or "recovered", no colours for
good or bad. A check-in answer is named by its scale ("fatigue 4"), never as a state of the
person. The texts travel to the phone in the snapshot, so there is one copy (D54).
"""

from __future__ import annotations

import math
from datetime import date

from coach.strength.texts import RUNG_NAMES

FOOTER = (
    "Rules on facts Garmin and MacroFactor can't see. The amounts are judgement; `coach referee "
    "evaluate` on the PC checks them against your next-day answers.",
    "Not medical advice: for an injury or illness, a clinician's advice comes first.",
)
# From rules version 3 (M15, D106) the app's own planner plans the lifting, not MacroFactor.
FOOTER_PLANNER = (
    "Rules on facts Garmin and the strength plan can't see. The amounts are judgement; `coach "
    "referee evaluate` on the PC checks them against your next-day answers.",
    FOOTER[1],
)

# The five scales of the check-in, as named on the card (D43's order).
SCALE_LABELS = {
    "recovery": "recovery",
    "sleep_quality": "sleep quality",
    "fatigue": "fatigue",
    "soreness": "soreness",
    "stress": "life stress",
}
ILLNESS_ABOVE_LABEL = "illness above the neck"

# Placeholders the phone fills from its own check-in (card.fill; journal_app/public/referee.js).
ANSWERS = "{answers}"
STEPS = "{steps}"

# The running outcomes in a few words, for tables and reports.
OUTCOME_WORDS = {
    "no_training": "no training (illness)",
    "no_running": "no running (injury)",
    "easy_illness": "easy only (illness)",
    "easy_injury": "easy only (injury)",
    "easy_week": "easy (the week after illness)",
    "easy_answers": "easy only (check-in answers)",
    "no_check_in": "as is, no check-in",
    "one_answer": "as is, one answer noted",
    "as_is": "as is",
}

PHASE_NAMES = {
    "base": "base",
    "build": "build",
    "peak": "peak",
    "taper": "taper",
    "race_week": "race week",
}
LEVEL_WORDS = {"hrv": "HRV trend lower than usual", "rhr": "resting-HR trend higher than usual"}


# --- dates and amounts ------------------------------------------------------------------------


def day_text(day: date) -> str:
    return f"{day:%a} {day.day} {day:%b}"


def date_text(day: date) -> str:
    return f"{day.day} {day:%b}"


def hours_text(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    minutes = round(seconds / 60)
    return f"{minutes // 60}h{minutes % 60:02d}"


def minutes_text(seconds: float) -> str:
    return f"{round(seconds / 60)} min"


def km_text(metres: float) -> str:
    km = metres / 1000
    return f"{km:.1f} km" if km < 10 else f"{km:.0f} km"


def metres_text(metres: float | None) -> str:
    return "-" if metres is None else f"{round(metres):,} m"


def sets_text(steps: int) -> str:
    return f"{steps} set{'' if steps == 1 else 's'}"


# --- running (D58) ----------------------------------------------------------------------------


def easy_swap(easy_workout: str, long_run: bool = False) -> str:
    kinds = (
        "intervals, tempo, threshold or a long run" if long_run else "intervals, tempo or threshold"
    )
    limit = "at most the same time" if long_run else "the same time"
    return f'if Garmin suggests {kinds}, run "{easy_workout}" for {limit}'


def running_texts(easy_workout: str, week_easy_day: date | None) -> dict[str, str]:
    """The running line for every outcome of the day's check-in (scope item 2)."""
    easy = f"Easy runs only: {easy_swap(easy_workout)}"
    texts = {
        "no_training": "No training today, and the rest of this week easy (your check-in: "
        "illness below the neck or fever).",
        "no_running": "No running today (your check-in: an injury prevents running).",
        "easy_illness": f"Easy only, if you train: {easy_swap(easy_workout, long_run=True)} "
        "(your check-in: illness above the neck).",
        "easy_injury": f"{easy} (your check-in: an injury limits running).",
        "easy_answers": f"{easy} (your check-in: {ANSWERS}).",
        "no_check_in": "Garmin's suggestion as is. No check-in for this day, so the app cannot "
        "see illness or injury.",
        "one_answer": f"Garmin's suggestion as is. Noted from your check-in: {ANSWERS}.",
        "as_is": "Garmin's suggestion as is: nothing in your check-in changes it.",
    }
    if week_easy_day is not None:
        texts["easy_week"] = (
            f"{easy} (illness below the neck or fever on {day_text(week_easy_day)}: the rest "
            "of that week easy)."
        )
    return texts


def _floor_minutes(seconds: float) -> str:
    return f"{math.floor(seconds / 60 + 1e-9)} min"


def _floor_km(metres: float) -> str:
    km = metres / 1000
    return f"{math.floor(km * 10 + 1e-9) / 10:.1f} km" if km < 10 else f"{math.floor(km + 1e-9)} km"


def heads_up(longest_s: float, longest_m: float, step: float, days: int) -> str:
    """The single-run limit (Frandsen et al. 2025): information, never an override. The limit is
    rounded down, so a run at the stated length may already be just past it."""
    percent = f"{step * 100:.0f} %"
    limit = _floor_minutes(longest_s * (1 + step))
    longest = minutes_text(longest_s)
    if longest_m > 0:
        limit += f" or {_floor_km(longest_m * (1 + step))}"
        longest += f", {km_text(longest_m)}"
    return (
        f"Heads-up: a run longer than {limit} would be more than {percent} above your longest "
        f"in the last {days} days ({longest})."
    )


def no_run_heads_up(days: int) -> str:
    return f"Heads-up: no run in the last {days} days, so there is no longest run to compare with."


# --- climbing (D60) ---------------------------------------------------------------------------


def climb_so_far(so_far: float, target: float | None) -> str:
    if target is None:
        return f"This week {metres_text(so_far)} so far."
    return f"This week {metres_text(so_far)} of {metres_text(target)}."


def climb_target_basis(average: float, step: float, peak: float, held: str | None) -> str:
    if held:
        return f"target held at your {metres_text(average)} average, not raised: {held}"
    if average + step > peak:
        return f"target capped at {metres_text(peak)} a week"
    return f"target: your {metres_text(average)} average + {metres_text(step)}"


def climb_text(
    so_far: float,
    target: float | None,
    basis: str | None,
    hills_workout: str,
    behind: bool,
    far: bool,
    weeks_needed: int,
    weeks: int,
) -> str:
    if target is None:
        return (
            f"No climb target yet: fewer than {weeks_needed} of the last {weeks} weeks have "
            f"enough watch days. {climb_so_far(so_far, None)}"
        )
    if not behind:
        reached = f"the {metres_text(target)} target is reached"
        return f"This week {metres_text(so_far)}: {reached} ({basis})."
    text = (
        f'If Garmin suggests a base or long run: take it on hills with "{hills_workout}", so the '
        f"effort stays where Garmin put it. {climb_so_far(so_far, target)[:-1]} ({basis})."
    )
    if far:
        text += " Far behind: a weekend hike counts too."
    return text


def climb_quiet(so_far: float, target: float | None) -> str:
    return f"No hill suggestion today: running is easy only or off. {climb_so_far(so_far, target)}"


# --- strength (D59) ---------------------------------------------------------------------------

LEG_RULE = (
    "Leg exercises: 1 set if Garmin shows a long or hard run tomorrow, or you ran one yesterday."
)
NONE_ILLNESS = "No strength training today (your check-in: illness below the neck or fever)."
NONE_INJURY = "No strength training today (your check-in: an injury prevents strength training)."
CHECK_IN_PART = f"your check-in: {ANSWERS}: {STEPS}"


def none_race_week(race: date) -> str:
    return f"No strength training: race week (race on {day_text(race)} {race.year})."


def strength_levels() -> list[str]:
    """The strength line for 0 steps, 1 step, and more (the phone fills in the number)."""
    fewer = "fewer per exercise than MacroFactor plans (at least 1 set), none to failure: stop "
    fewer += "1–2 reps short."
    return ["As MacroFactor plans.", f"1 set {fewer}", f"{STEPS} sets {fewer}"]


# From rules version 3 (M15, D106) the strength line is the planner's session and its rung: the
# same steps, the planner's two added causes, and its caps on sessions (strength/dose.py).
LEG_RULE_PLANNER = (
    "Leg lifts at the floor after a long or hard run yesterday, or before one on Garmin's plan "
    "tomorrow: the Strength tab asks."
)


# Rules version 4 (D109): the office micro-session's line, as planned or mobility only.
MICRO_LINES = (
    "Micro-session: on the Strength tab, 10 minutes or less at the easy letter.",
    "Micro-session: mobility only (rung 3 or more, or your illness or injury answer).",
)


def planner_lines(session: str) -> list[str]:
    """The strength line for each rung of the planner's session (rung 0 to 4)."""
    return [f"Session {session}, rung {rung}: {name}." for rung, name in enumerate(RUNG_NAMES)]


def phase_part(phase: str, source: str, since: date | None, race: date | None, steps: int) -> str:
    name = PHASE_NAMES[phase]
    if source == "recorded" and since is not None:
        where = f"recorded {date_text(since)}"
    elif source == "race" and race is not None:
        where = f"from the race date, {day_text(race)}"
    else:
        where = "nothing recorded yet"
    return f"Garmin's phase: {name}, {where}: {steps}"


def running_up_part(load_7, time_7, average, time_average, weeks: int, steps: int) -> str:
    return (
        f"running up: load {load_7:.0f} ({hours_text(time_7)}) in the last 7 days against "
        f"{average:.0f} ({hours_text(time_average)}) a week in the {weeks} weeks before: {steps}"
    )


def watch_part(found: list[tuple[str, int]], steps: int) -> str:
    """found: (kind, days) for each watch signal past its threshold."""
    words = []
    for kind, days in found:
        if kind == "strong":
            words.append(f"HRV and resting HR together strong on {days} of the last 7 days")
        else:
            words.append(f"{LEVEL_WORDS[kind]} on {days} of the last 7 days")
    return f"watch: {'; '.join(words)}: {steps}"


def check_ins_part(count: int, steps: int) -> str:
    return f"check-ins: {count} of the last 7 past a cut-off: {steps}"


def injury_part(steps: int) -> str:
    return f"your check-in: an injury limits strength training: {steps}"


# --- what the app could not see, and the counters ---------------------------------------------

NO_WATCH = "No watch trend in the last 7 days: the watch rule could not be checked."
NO_RUNNING_LOAD = "Running workload: too few watch days in the last 4 weeks to compare."
NO_RACE = "No race date set: no taper or race week."
NO_WORKOUTS = "No MacroFactor workout export yet: the sets done are not known here."


def workouts_age(last: date, card_date: date) -> str:
    age = (card_date - last).days
    when = "yesterday" if age == 1 else f"{age} days before this card"
    return (
        f"MacroFactor workouts exported up to {date_text(last)} ({when}): later sets are not "
        "known here."
    )


def changed_count(changed: int, cards: int, planner: bool = False) -> str:
    plans = (
        "Garmin's plan or the planned strength session"
        if planner
        else ("Garmin's or MacroFactor's plan")
    )
    return (
        f"The app changed {plans} on {changed} of the last {cards} "
        f"day{'' if cards == 1 else 's'} with a card."
    )


def review_due(why: str) -> str:
    return f"A review of the referee is due ({why}): run `coach referee review` on the PC."


def strength_review_due(why: str) -> str:
    return f"A review of the strength plans is due ({why}): run `coach strength review` on the PC."
