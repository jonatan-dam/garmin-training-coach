"""The strength planner's own wording (M15 scope 13): generic, one copy, travelling to the phone.

Every line names its fact (D61); the rungs, caps and pace say they are judgement; nothing
claims a cause, and nothing calls the person tired or recovered (M7). The method's own texts
(the in-session rules, the letters' meanings, the kinds' names) come from the rules file.
"""

from __future__ import annotations

from datetime import date

FOOTER = "Not medical advice: for pain, an injury or an illness, a clinician's advice comes first."
JUDGEMENT = "The rungs, caps and pace are the app's judgement, not yet tested on you."

LEG_QUESTION = "A long or hard run yesterday, or one on Garmin's plan for tomorrow?"
LEG_YES = "your answer: a long or hard run yesterday or tomorrow: lower-body lifts at the floor"
HEAVY_PART = "the last warm-up set felt heavy: 1 more step for this lift"
WARM_UP_QUESTION = "Warm-up done. The last set felt:"

RUNG_TEXTS = (
    "as planned",
    "nothing at the hard letter: an RM aimed at it aims at the middle letter, and follow-ups "
    "stop before it",
    "as rung 1, and follow-ups stop at their goal; tier-3 lifts do one set fewer; nothing moves "
    "forward or back",
    "as rung 2, and no RM: follow-ups only, at the planned weight and the easy letter, half "
    "their goal (at least 1)",
    "the floor: one follow-up set per lift, at the easy letter",
)
# Each rung in plain words, as the Strength tab heads a session (journal_app/public/strength_tab.js
# has the same list; a test keeps them equal) and as the referee's card names it (rules version 3).
RUNG_NAMES = (
    "as planned",
    "a little lighter",
    "lighter",
    "much lighter",
    "the lightest version (the floor)",
)
NONE_TEXT = "No strength training today"

NO_DAY_DOSE = (
    "No card from the PC for this day: the dose is Garmin's phase and your check-in only. The "
    "PC's running workload, watch trends and check-in stretch could not be seen."
)
NO_PHASE_DAY = (
    "The PC's last update does not reach this day: the dose uses the last day it sent, and "
    "Garmin's phase could have changed since."
)
NO_CHECK_IN = "No check-in for this day: the app cannot see illness, injury or your answers."
NOT_SEEN = (
    "Logged on this phone since the PC's last update: the PC has not planned from it yet, so "
    "this session repeats that one's prescription, held."
)


def day_text(day: date) -> str:
    return f"{day:%a} {day.day} {day:%b}"


def kg_text(kg: float | None, bodyweight: bool = False) -> str:
    if kg is None:
        return "your choice"
    text = f"{kg:g} kg"
    return f"+{text} added" if bodyweight else text


def rung_line(session: str, rung: int | None, parts: list[str]) -> str:
    if rung is None:
        return f"Session {session}: {NONE_TEXT.lower()}"
    head = f"Session {session}, rung {rung}"
    return f"{head}: {' · '.join(parts)}" if parts else head


# Templates the phone fills in too (journal_app/public/strength.js), so the wording has one copy.
FLOOR_SESSIONS = (
    "{count} strength sessions in the {days} days before: this one at the floor (cap, judgement)"
)
FLOOR_REST_ONE = "no rest day since the last session: the floor (cap, judgement)"
FLOOR_REST = "fewer than {days} rest days since the last session: the floor (cap, judgement)"
NO_PLAN_DAY = "No strength training today: the PC has not sent a plan for this day."


def floor_sessions(count: int, days: int) -> str:
    return FLOOR_SESSIONS.replace("{count}", str(count)).replace("{days}", str(days))


def floor_rest(days: int) -> str:
    return FLOOR_REST_ONE if days == 1 else FLOOR_REST.replace("{days}", str(days))


def poor_part(count: int, steps: int) -> str:
    return f"the last {count} sessions each had 2 or more lifts harder than planned: {steps}"


# --- reasons on a lift's prescription ---------------------------------------------------------


def estimate_reason(note: str) -> str:
    base = "a starting estimate until a rated RM replaces it"
    return f"{base} ({note})" if note else base


NO_ESTIMATE = "no starting estimate: work up to the RM at the easy letter and enter the weight"
FIRST_SESSIONS = "a new lift: the RM at the easy letter for its first sessions (J8)"


def reentry_reason(days: int, lighter: bool) -> str:
    text = f"{days} days since this lift: the easy letter and no load increase (J9)"
    return text + ", one increment lighter" if lighter else text


def change_reason(change: str) -> str:
    return f"last time: {change}"


CHANGES = {
    "heavier": "one increment heavier",
    "heavier_more": "{n} increments heavier (the easy letter with 4 or more left, J1)",
    "lighter": "one increment lighter",
    "more_reps": "one more rep on the RM",
    "fewer_reps": "{n} fewer reps on the RM (harder than planned {times} times in a row, J1)",
    "fewer_reps_grade": "{n} fewer reps on the RM (its grade's next step)",
    "more_follow_ups": "one more follow-up set",
    "hold": "the same plan",
    "held": "a session at rung 2 or more: the same plan (held)",
    "pain": "pain ended the lift: the same plan",
    "missed": "the RM's reps were missed: the same weight and target (J11)",
    "missed_lighter": "the RM's reps were missed {n} times in a row: one increment lighter (J11)",
    "harder": "harder than planned: the same plan (J1)",
    "pace_load": "a load increase at most once in {days} days (pace, judgement): the same weight",
    "pace_reps": "more reps at most every {n} sessions (pace, judgement): the same reps",
    "reentry_load": "re-entry: no load increase (J9)",
    "to_intensifying": "accumulating done: {reps} reps at {n} increments heavier (J4)",
    "to_accumulating": "intensifying done after {n} sessions at the lowest good grade (J13)",
    "skipped": "not done: the same plan",
}


def change_text(key: str, **values) -> str:
    return CHANGES[key].format(**values)


def phase_reason(phase: str, since: str | None) -> str:
    return f"{phase} since {since}" if since else phase


def stall_reason(count: int) -> str:
    return f"no progress in its last {count} sessions (a stall, J13)"


# --- office micro-sessions (D109) ------------------------------------------------------------

MICRO_TITLE = "Micro-session ({minutes} min)"
MICRO_EASY = (
    "Every set at the easy letter (2 or more reps left): no RM, nothing harder. A set harder than "
    "easy ends that item."
)
MICRO_NOT_TODAY = "No micro-session today: they are offered on {days}."
MICRO_NO_ITEMS = (
    "No micro item fits today's rules (the leg rule, a main session's lifts, the time)."
)
MICRO_MOBILITY = "Mobility only today: {why}."
MICRO_WHY_RUNG = "the day's dose is at rung {rung}"
MICRO_WHY_ILLNESS = "your check-in: illness above the neck"
MICRO_WHY_INJURY = "your check-in: an injury limits strength training"
MICRO_LEG_YES = "your answer: a long or hard run yesterday or tomorrow: no lower-body item today"
MICRO_START_SMALL = "One item a day until {date} (start small, then {items})."
MICRO_PRACTICE_EASY = "{share} % of {kg}, your latest weight at the easy letter"
MICRO_PRACTICE_PLAN = (
    "{share} % of {kg}, the lift's planned weight (no weight at the easy letter logged yet)"
)
MICRO_LIGHTER = "lighter, with fewer warm-up sets, to fit the {minutes} minutes"
MICRO_MOVED = "{owed} of this week's {weekly} sets still to do (moved from session {session})"
MICRO_NO_WEIGHT = (
    "No weight yet: choose one you can lift at the easy letter, and enter it under Edit."
)
MICRO_SPEED = "Bar speed?"
MICRO_SPEEDS = (("fast", "fast"), ("usual", "as usual"), ("slow", "slow"))
MICRO_DONE = "Done as planned"
MICRO_EDIT = "Edit"
MICRO_TIME_UP = "Time is up: the micro-session ends here. Log what you did."
MICRO_JUDGEMENT = (
    "The timing model, the share, the item order and the load estimate are the app's "
    "judgement (D109)."
)
