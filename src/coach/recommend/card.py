"""The daily card (M9 scope item 1): a plan made on the PC, and its resolution with the day's
check-in.

`make_plan(facts, settings)` holds everything that does not depend on the day's check-in, plus
the running and strength lines prepared for every outcome. `resolve(plan, answers)` counts the
answers past their cut-offs and picks the lines. The phone runs the same `resolve` in JavaScript
(journal_app/public/referee.js) on its own check-in, so the card is right as soon as you have
checked in with the PC off (D63); a test with shared fixtures keeps the two equal.
"""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from coach.recommend import rules, texts
from coach.recommend.settings import RefereeSettings
from coach.strength import texts as strength_texts

# The running outcomes, most restrictive first (scope item 2). The phone has the same list.
OUTCOMES = (
    "no_training",
    "no_running",
    "easy_illness",
    "easy_injury",
    "easy_week",
    "easy_answers",
    "no_check_in",
    "one_answer",
    "as_is",
)
CHANGED_RUNNING = frozenset(OUTCOMES[:6])  # the outcomes that change Garmin's suggestion
SUGGEST_HILLS = frozenset(("no_check_in", "one_answer", "as_is"))
ANSWER_KEYS = (
    "recovery",
    "sleep_quality",
    "fatigue",
    "soreness",
    "stress",
    "illness",
    "injury_running",
    "injury_strength",
    "yesterday_training",
)


def make_plan(facts: dict, s: RefereeSettings) -> dict:
    """The card for `facts['date']`, before the day's check-in. Pure: the same facts and
    settings always give the same plan (replay relies on it)."""
    day = rules.card_day(facts)
    race = s.race_day()
    phase = rules.phase(facts, s)
    base = phase.steps or 0
    parts = [texts.phase_part(phase.name, phase.source, phase.since, race, base)]
    causes = (rules.running_up(facts, s), rules.watch(facts, s), rules.check_in_stretch(facts, s))
    for cause in causes:
        if cause.status == "fires":
            parts.append(cause.part)
            base += cause.steps

    version = rules.rules_version(facts)
    week_easy = rules.week_easy_day(facts)
    running = texts.running_texts(s.easy_workout, week_easy)
    climb = rules.climb(facts, s)
    basis = None
    if climb.target is not None:
        basis = texts.climb_target_basis(climb.average, s.climb_step_m, s.climb_peak_m, climb.held)
    climbing = texts.climb_text(
        climb.so_far,
        climb.target,
        basis,
        s.hills_workout,
        climb.behind,
        climb.far,
        s.climb_min_weeks,
        s.climb_weeks,
    )
    strength = {
        "none": texts.none_race_week(race) if phase.steps is None and race else None,
        "base": base if phase.steps is not None else 0,
        "parts": parts if phase.steps is not None else [],
        "answer": s.steps_answer,
        "illness": s.steps_illness,
        "illness_label": texts.ILLNESS_ABOVE_LABEL,
        "injury": s.steps_injury,
        "injury_part": texts.injury_part(s.steps_injury),
        "check_in_part": texts.CHECK_IN_PART,
        "levels": texts.strength_levels(),
        "none_lines": [
            {"outcome": "illness", "text": texts.NONE_ILLNESS},
            {"outcome": "injury", "text": texts.NONE_INJURY},
        ],
        "leg_rule": texts.LEG_RULE,
    }
    if version >= rules.PLANNER_FROM:
        strength["leg_rule"] = texts.LEG_RULE_PLANNER
        strength["planner"] = planner_block(facts["strength"], day)
    return {
        "date": facts["date"],
        "made_at": facts["made_at"],
        "rules_version": version,
        "cutoffs": rules.cutoffs(),
        "running": {
            "heads_up": rules.heads_up(facts, s),
            "week_easy": week_easy is not None,
            "easy_answers": s.easy_answers,
            "lines": [{"outcome": o, "text": running[o]} for o in OUTCOMES if o in running],
        },
        "climbing": {"text": climbing, "quiet": texts.climb_quiet(climb.so_far, climb.target)},
        "strength": strength,
        "info": _info(facts, s, causes, day, version),
        "footer": list(texts.FOOTER_PLANNER if version >= rules.PLANNER_FROM else texts.FOOTER),
    }


def _info(facts: dict, s: RefereeSettings, causes, day: date, version: int) -> list[str]:
    """What the app could not see, how often it changed anything, and a due review."""
    running_up, watch, _stretch = causes
    planner = version >= rules.PLANNER_FROM
    lines = []
    if running_up.status == "unknown":
        lines.append(texts.NO_RUNNING_LOAD)
    if watch.status == "unknown":
        lines.append(texts.NO_WATCH)
    if s.race_day() is None:
        lines.append(texts.NO_RACE)
    # MacroFactor's export says which sets are known only before the switch: from it, the sets
    # come from the app's own log (D103).
    if not planner:
        last = facts.get("workouts_last_date")
        if last is None:
            lines.append(texts.NO_WORKOUTS)
        else:
            lines.append(texts.workouts_age(date.fromisoformat(last), day))
    known = [v for v in facts.get("changed_last_7") or [] if v is not None]
    if known:
        lines.append(texts.changed_count(sum(known), len(known), planner))
    due = rules.review_due(facts, s)
    if due:
        lines.append(texts.review_due(due))
    strength_due = rules.strength_review_due(facts)
    if strength_due:
        lines.append(texts.strength_review_due(strength_due))
    return lines


# --- the strength planner's session (rules version 3, M15 D106) --------------------------------


def floor_part(day: date, session_dates, max_sessions_7d: int, min_rest_days: int) -> str | None:
    """Why a session on `day` starts at the floor, or None (D104's caps, judgement): as many
    sessions in the 7 days before as the cap allows, or too few rest days since the last one.
    Only sessions dated before `day` count. strength/dose.py's `session_dose` uses the same."""
    earlier = sorted(date.fromisoformat(d) for d in session_dates if d < day.isoformat())
    in_week = [d for d in earlier if day - timedelta(days=6) <= d]
    if len(in_week) >= max_sessions_7d:
        return strength_texts.floor_sessions(len(in_week), 7)
    if earlier and (day - earlier[-1]).days <= min_rest_days:
        return strength_texts.floor_rest(min_rest_days)
    return None


def planner_block(planner: dict, day: date) -> dict:
    """What the phone needs to turn the day's steps into the planner's rung (the same as the
    Strength tab's dose, strength/dose.py): the session, the planner's own added step, where
    each rung starts, and the floor when the session would come too soon."""
    out = {
        "session": planner["session"],
        "poor_steps": planner["poor_steps"],
        "poor_part": planner["poor_part"],
        "rung_starts": list(planner["rung_starts"]),
        "floor_part": floor_part(
            day,
            planner["session_dates"],
            planner["max_sessions_7d"],
            planner["min_rest_days"],
        ),
        "lines": texts.planner_lines(planner["session"]),
    }
    if micro_day(planner, day):
        out["micro"] = list(texts.MICRO_LINES)
    return out


def micro_day(planner: dict, day: date) -> bool:
    """Whether `day` is an office micro-session day under rules version 4 (D109)."""
    start = planner.get("micro_from")
    if not start or day < date.fromisoformat(start):
        return False
    return day.isoweekday() in (planner.get("micro_days") or [])


def micro_line(planner: dict, steps: int, answers: dict | None) -> str | None:
    """The micro-session's line from M9's steps alone (no poor-session step, no floor: D104
    ignores micro-sessions): mobility only at rung 3 or more, or with an illness or injury
    answer."""
    lines = planner.get("micro")
    if not lines:
        return None
    rung = sum(1 for start in planner["rung_starts"] if steps >= start)
    answers = answers or {}
    flagged = (
        rung >= 3
        or answers.get("illness") == "above_neck"
        or answers.get("injury_strength") == "limits"
    )
    return lines[1] if flagged else lines[0]


def planner_rung(planner: dict, steps: int, parts: list[str]) -> tuple[int, int]:
    """The rung of the planner's session from M9's steps: (all steps, the rung). Appends the
    planner's own reasons to `parts`."""
    steps += planner["poor_steps"]
    if planner["poor_steps"] and planner["poor_part"]:
        parts.append(planner["poor_part"])
    rung = sum(1 for start in planner["rung_starts"] if steps >= start)
    if planner["floor_part"]:
        rung = 4
        parts.append(planner["floor_part"])
    return steps, min(rung, 4)


# --- the day's check-in -----------------------------------------------------------------------


def fill(template: str, **values: str) -> str:
    """The phone's own words in a prepared line: `{answers}` and `{steps}`."""
    for name, value in values.items():
        template = template.replace("{" + name + "}", value)
    return template


def check_in_answers(answers: dict | None) -> dict | None:
    """Only the answers the referee reads (never notes or pain location)."""
    if answers is None:
        return None
    return {key: answers.get(key) for key in ANSWER_KEYS if answers.get(key) is not None}


def answers_from_row(row) -> dict:
    """The referee's answers from a `journal_morning` row, as plain Python values."""
    found = {}
    for key in ANSWER_KEYS:
        value = row.get(key) if hasattr(row, "get") else None
        if value is None or value is pd.NA or (isinstance(value, float) and pd.isna(value)):
            continue
        found[key] = value.item() if hasattr(value, "item") else value
    return found


def running_outcome(plan: dict, answers: dict | None, past: int) -> str:
    illness = answers.get("illness") if answers else None
    injury = answers.get("injury_running") if answers else None
    if illness == "below_neck_or_fever":
        return "no_training"
    if injury == "prevents":
        return "no_running"
    if illness == "above_neck":
        return "easy_illness"
    if injury == "limits":
        return "easy_injury"
    if plan["running"]["week_easy"]:
        return "easy_week"
    if answers is None:
        return "no_check_in"
    if past >= plan["running"]["easy_answers"]:
        return "easy_answers"
    if past >= 1:
        return "one_answer"
    return "as_is"


def _line(lines: list[dict], outcome: str) -> str:
    return next(line["text"] for line in lines if line["outcome"] == outcome)


def _none(text: str, planner: bool) -> dict:
    found = {"none": True, "steps": None, "text": text, "parts": [], "leg_rule": None}
    return {**found, "rung": None} if planner else found


def _strength(plan: dict, answers: dict | None, past: list[str]) -> dict:
    """The strength line. From rules version 3 (a `planner` part in the plan) the steps choose
    a rung of the planner's session, as the Strength tab's dose does, and the result says which
    (`rung`); before it, the line is M9's sets fewer than MacroFactor plans."""
    strength = plan["strength"]
    planner = strength.get("planner")
    if strength["none"]:
        return _none(strength["none"], planner is not None)
    illness = answers.get("illness") if answers else None
    injury = answers.get("injury_strength") if answers else None
    for outcome, found in (
        ("illness", illness == "below_neck_or_fever"),
        ("injury", injury == "prevents"),
    ):
        if found:
            return _none(_line(strength["none_lines"], outcome), planner is not None)
    names, steps = list(past), len(past) * strength["answer"]
    if illness == "above_neck":
        names.append(strength["illness_label"])
        steps += strength["illness"]
    parts = list(strength["parts"])
    if names:
        parts.append(fill(strength["check_in_part"], answers=", ".join(names), steps=str(steps)))
    if injury == "limits":
        parts.append(strength["injury_part"])
        steps += strength["injury"]
    total = strength["base"] + steps
    if planner is not None:
        micro = micro_line(planner, total, answers)
        total, rung = planner_rung(planner, total, parts)
        found = {
            "none": False,
            "steps": total,
            "rung": rung,
            "text": planner["lines"][rung],
            "parts": parts,
            "leg_rule": strength["leg_rule"],
        }
        return {**found, "micro": micro} if micro else found
    levels = strength["levels"]
    text = fill(levels[min(total, len(levels) - 1)], steps=str(total))
    return {
        "none": False,
        "steps": total,
        "text": text,
        "parts": parts,
        "leg_rule": strength["leg_rule"],
    }


def strength_steps(plan: dict, answers: dict | None) -> dict:
    """The strength part of `resolve` alone: M9's steps with the day's check-in. The strength
    planner (M15, D100) turns these steps into a rung of its own session; `plan` needs only
    "strength" (M9's strength block) and "cutoffs"."""
    answers = check_in_answers(answers)
    return _strength(plan, answers, rules.scales_past(answers, plan["cutoffs"]))


def resolve(plan: dict, answers: dict | None) -> dict:
    """The card as shown, given the day's check-in answers (None: no check-in)."""
    answers = check_in_answers(answers)
    past = rules.scales_past(answers, plan["cutoffs"])
    outcome = running_outcome(plan, answers, len(past))
    climbing = plan["climbing"]["text" if outcome in SUGGEST_HILLS else "quiet"]
    return {
        "date": plan["date"],
        "check_in": answers is not None,
        "running": {
            "outcome": outcome,
            "text": fill(_line(plan["running"]["lines"], outcome), answers=", ".join(past)),
            "heads_up": plan["running"]["heads_up"],
        },
        "climbing": climbing,
        "strength": _strength(plan, answers, past),
        "info": list(plan["info"]),
        "footer": list(plan["footer"]),
    }


def changed(resolved: dict) -> bool:
    """Whether the card changed what Garmin or the strength plan says (the override counter,
    D61): MacroFactor's sets before the switch, the planner's session (a rung above 0) from it."""
    strength = resolved["strength"]
    lighter = (strength["rung"] if "rung" in strength else strength["steps"]) or 0
    return resolved["running"]["outcome"] in CHANGED_RUNNING or strength["none"] or lighter > 0


def card_text(resolved: dict, title: str) -> str:
    """The card as text, for `coach today`."""
    lines = [title]

    def block(label: str, first: str, more: list[str]) -> None:
        lines.append(f"{label:<10}{first}")
        lines.extend(f"{'':<10}{line}" for line in more)

    running = resolved["running"]
    block("Running", running["text"], [running["heads_up"]] if running["heads_up"] else [])
    block("Climbing", resolved["climbing"], [])
    strength = resolved["strength"]
    extra = [*strength["parts"], *([strength["leg_rule"]] if strength["leg_rule"] else [])]
    if strength.get("micro"):
        extra.append(strength["micro"])
    block("Strength", strength["text"], extra)
    lines.append("")
    lines.extend(resolved["info"])
    lines.extend(resolved["footer"])
    return "\n".join(lines)
