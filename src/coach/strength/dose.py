"""The day's dose (M15 scope 4, D100): M9's steps choose a rung of the planned session.

M9's causes and their steps are unchanged: Garmin's phase, the running workload, the watch, the
7-day check-ins and today's answers, with none on illness below the neck, an injury that
prevents strength training, or race week. The PC prepares the strength block of the referee's
card for today and tomorrow (`dose_days`), and Garmin's phase alone for the days after, so the
phone can resolve the day with its own check-in and the PC off (`session_dose`, mirrored in
journal_app/public/strength.js).

Added here, the app's judgement (J2, D104):
- two poor sessions in a row add a step to the next session;
- a session too soon (no rest day, or the 7-day cap reached) starts at the floor;
- the leg question puts the lower-body lifts at the floor;
- a heavy last warm-up set adds a step for that lift.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from coach.recommend import card as referee_card
from coach.recommend import rules as referee_rules
from coach.recommend import texts as referee_texts
from coach.recommend.facts import RecordView, gather_facts
from coach.recommend.settings import RefereeSettings
from coach.strength import texts
from coach.strength.settings import StrengthSettings

# The keys of M9's strength block that are the same on every day: sent once.
CONSTANT_KEYS = (
    "answer",
    "illness",
    "illness_label",
    "injury",
    "injury_part",
    "check_in_part",
    "levels",
    "none_lines",
    "leg_rule",
)


def _phase_day(day: date, recorded: dict | None, s: RefereeSettings) -> dict:
    """Garmin's phase alone for a day without a card: its steps, or none in race week."""
    phase = referee_rules.phase({"date": day.isoformat(), "phase": recorded}, s)
    race = s.race_day()
    if phase.steps is None:
        return {
            "date": day.isoformat(),
            "card": False,
            "none": referee_texts.none_race_week(race),
            "base": 0,
            "parts": [],
        }
    part = referee_texts.phase_part(phase.name, phase.source, phase.since, race, phase.steps)
    return {
        "date": day.isoformat(),
        "card": False,
        "none": None,
        "base": phase.steps,
        "parts": [part],
    }


def dose_days(
    tables, made_at: datetime, s: RefereeSettings, record: RecordView | None, days: int
) -> tuple[dict, list[dict]]:
    """M9's strength block for today and tomorrow, and the phase alone for the days after:
    (the constant keys, one entry per day)."""
    record = record or RecordView()
    today = made_at.date()
    constants: dict = {}
    out = []
    for offset in range(2):
        day = today + timedelta(days=offset)
        facts = gather_facts(tables, day, made_at, record)
        block = referee_card.make_plan(facts, s)["strength"]
        constants = {key: block[key] for key in CONSTANT_KEYS}
        out.append(
            {
                "date": day.isoformat(),
                "card": True,
                "none": block["none"],
                "base": block["base"],
                "parts": list(block["parts"]),
            }
        )
    recorded = None
    if record.phases:
        made = made_at.isoformat()
        found = [p for p in record.phases if p["recorded_at"] <= made]
        if found:
            latest = max(found, key=lambda p: (p["effective_date"], p["recorded_at"]))
            recorded = {"phase": latest["phase"], "since": latest["effective_date"]}
    for offset in range(2, days):
        day = today + timedelta(days=offset)
        known = recorded if recorded and recorded["since"] <= day.isoformat() else None
        out.append(_phase_day(day, known, s))
    return constants, out


@dataclass
class Dose:
    """A session's dose on a date, given the day's check-in."""

    none: bool
    text: str | None  # the none line, when there is no strength
    steps: int
    rung: int | None
    parts: list[str] = field(default_factory=list)
    info: list[str] = field(default_factory=list)


def day_for(days: list[dict], day: date) -> tuple[dict | None, list[str]]:
    """The PC's entry for `day`, else its last day (with a note), never another day's card."""
    iso = day.isoformat()
    found = next((d for d in days if d["date"] == iso), None)
    if found is not None:
        info = [] if found["card"] else [texts.NO_DAY_DOSE]
        return found, info
    earlier = [d for d in days if d["date"] < iso]
    if not earlier:
        return None, []
    last = max(earlier, key=lambda d: d["date"])
    phase_only = {**last, "card": False, "date": iso}
    if last["card"]:
        phase_only["parts"] = phase_only["parts"][:1]
    return phase_only, [texts.NO_DAY_DOSE, texts.NO_PHASE_DAY]


def session_dose(
    constants: dict,
    days: list[dict],
    cutoffs: list[dict],
    day: date,
    answers: dict | None,
    s: StrengthSettings,
    poor_steps: int = 0,
    poor_part: str | None = None,
    session_dates: list[str] | tuple = (),
) -> Dose:
    """The rung of a session on `day` (the phone's date) with its check-in (None: none).
    `session_dates`: the dates of strength sessions done before, as far as known."""
    entry, info = day_for(days, day)
    if entry is None:
        return Dose(
            True,
            texts.NO_PLAN_DAY,
            0,
            None,
            [],
            [texts.NO_DAY_DOSE],
        )
    block = {**constants, **{k: entry[k] for k in ("none", "base", "parts")}}
    resolved = referee_card.strength_steps({"strength": block, "cutoffs": cutoffs}, answers)
    if answers is None:
        info = [*info, texts.NO_CHECK_IN]
    if resolved["none"]:
        return Dose(True, resolved["text"], 0, None, [], info)
    steps = resolved["steps"] + poor_steps
    parts = list(resolved["parts"])
    if poor_steps and poor_part:
        parts.append(poor_part)
    rung = s.rung_for(steps)
    floor = referee_card.floor_part(day, session_dates, s.max_sessions_7d, s.min_rest_days)
    if floor:
        rung = 4
        parts.append(floor)
    return Dose(False, None, steps, min(rung, 4), parts, info)


def lift_rung(
    session_rung: int, steps: int, lower: bool, leg: str | None, heavy: bool, s: StrengthSettings
) -> int:
    """A lift's rung: the session's, the floor for lower-body lifts after a yes to the leg
    question, and one more step after a heavy last warm-up set (J2)."""
    rung = session_rung
    if leg == "yes" and lower:
        return 4
    if heavy and s.heavy_warm_up:
        rung = max(rung, s.rung_for(steps + s.heavy_warm_up_steps))
    return min(rung, 4)
