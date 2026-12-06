"""The phone snapshot (D52, D54): what the journal app's Today tab shows, as plain JSON.

Every number comes from `analysis/views.py`, the functions behind the PC's Today page. Dates are
absolute: the phone words them relative to its own date, so an evening snapshot read the next
morning says "yesterday", and last night shows as not in yet. Fixed wording that carries a
caution (the D42 footer, each score's wording) travels in the snapshot, so there is one copy.

It never holds the API key, raw files, GPS, notes, food or body weight. `encode` refuses any key
outside `ALLOWED_PATHS`, so a new field cannot leave the PC unnoticed, and the Worker applies
the same size and shape limits again (journal_app/src/snapshot.js).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime

import pandas as pd

from coach.analysis import views
from coach.analysis.deviations import FOOTER
from coach.features.config import RecoveryConfig

SCHEMA = 1
DAYS = 14
PHONE_SOURCES = ("Garmin", "Workouts")  # food and weight are not shown on the phone
NUMBER_DECIMALS = 2

# The same limits as the Worker's (journal_app/src/snapshot.js); a test keeps them equal.
MAX_BYTES = 65_536
MAX_DEPTH = 6
MAX_ITEMS = 100
MAX_STRING = 500

_METRIC = ("metric", "label", "value", "text", "usual", "usual_text", "score", "level")
_METRIC += ("partial", "wording")
_DAY_METRIC = (*_METRIC, "trend_text", "trend_score", "sustained")
# D52's session fields; session RPE (0–10, the journal's over the watch's) added by the user,
# 2026-11-06.
_SESSION = ("sport", "duration_text", "distance_text", "climb_text", "trimp_text", "session_rpe")
_ITEM = ("key", "label", "value", "text", "average", "compare", "note")
_CONTEXT = ("date", "metric", "label", "word", "flagged_days", "too_few_days", "logged")
# The referee's card plans for today and tomorrow (M9, D63 widens D52): fixed texts and the
# numbers the phone needs to resolve them with its own check-in (journal_app/public/referee.js).
_CARD = ("date", "made_at", "rules_version", "cutoffs", "running", "climbing", "strength")
_CARD += ("info", "footer")
_STRENGTH = ("none", "base", "parts", "answer", "illness", "illness_label", "injury")
_STRENGTH += ("injury_part", "check_in_part", "levels", "none_lines", "leg_rule", "planner")
# From rules version 3 (M15, D106): the planner's session, and what turns the day's steps into
# its rung on the phone (referee.js), as the Strength tab's dose does.
_CARD_PLANNER = ("session", "poor_steps", "poor_part", "rung_starts", "floor_part", "lines")
_CARD_PLANNER += ("micro",)  # rules version 4 (D109): the micro-session's two lines
# The strength planner (M15, D102 widens D52): the next occurrence of every session, every number
# the phone's session engine can show, and the dose for today, tomorrow and the days after
# (journal_app/public/strength.js). Bodyweight lifts carry the added load only.
_PLANNER = ("schema", "mode", "made_at", "plan", "session_mode", "rules_version", "rules_date")
_PLANNER += ("letters", "next", "sessions", "lifts", "poor_steps", "poor_part", "recent")
_PLANNER += ("seen", "log_until", "dose", "days", "cutoffs", "context", "problems", "texts")
_PLANNER += ("micro", "micro_items")
_PLANNER_LIFT = ("lift", "tier", "region", "lower", "added_load", "increment", "kg", "phase")
_PLANNER_LIFT += ("estimate", "reentry", "rest", "letter", "reps", "rm_rest", "branches")
_PLANNER_LIFT += ("warmup", "range", "sets", "gap_easy_from", "gap_lighter_from", "lighter_kg")
_PLANNER_LIFT += ("lighter_warmup", "phase_text", "reasons", "session")
_PLANNER_CONTEXT = ("stops_lowest", "rest_bounds_extra", "adjust_order", "extra_rest_s")
_PLANNER_CONTEXT += ("harder_rest_top", "harder_shift_letter", "harder_cap_at_goal", "rung_starts")
_PLANNER_CONTEXT += ("heavy_warm_up",)
_PLANNER_CONTEXT += ("heavy_warm_up_steps", "max_sessions_7d", "min_rest_days", "kinds")
_PLANNER_CONTEXT += ("missed",)
_PLANNER_TEXTS = ("card_title", "card_rules", "rungs", "leg_question", "leg_yes", "heavy")
_PLANNER_TEXTS += ("warm_up_question", "not_seen", "no_day_dose", "no_phase_day", "no_check_in")
_PLANNER_TEXTS += ("no_plan_day", "floor_sessions", "floor_rest_one", "floor_rest", "judgement")
_PLANNER_TEXTS += ("footer",)
_PLANNER_DOSE = ("answer", "illness", "illness_label", "injury", "injury_part", "check_in_part")
_PLANNER_DOSE += ("levels", "none_lines", "leg_rule")
# Office micro-sessions (D109): the rules the phone picks the day's items by, and the candidates
# (`micro_items`, beside `micro` so a practice's warm-up stays within the depth limit).
_MICRO = ("schema", "days", "start", "start_weeks", "items_max", "share", "practice_sets")
_MICRO += ("practice_reps", "moved_sets", "timing", "week", "seen", "log_until", "texts")
_MICRO_TIMING = ("budget_s", "rep_s", "setup_s", "rest_s", "warm_up_s", "change_s", "between_s")
_MICRO_ITEM = ("item", "kind", "lift", "session", "region", "last", "kg", "reps", "range")
_MICRO_ITEM += ("weekly", "owed", "count", "minutes", "from_kg", "from", "variant", "warmup")
_MICRO_TEXTS = ("title", "easy", "not_today", "no_items", "mobility", "why_rung", "why_illness")
_MICRO_TEXTS += ("why_injury", "leg_yes", "start_small", "practice_easy", "practice_plan")
_MICRO_TEXTS += ("lighter", "moved", "speed", "speeds", "done", "edit", "time_up", "judgement")
_MICRO_TEXTS += ("no_kg",)


def _paths(prefix: str, keys: Iterable[str]) -> set[str]:
    return {f"{prefix}.{key}" for key in keys}


ALLOWED_PATHS = frozenset(
    {
        "schema",
        "today",
        "published_at",
        "garmin_fetched_at",
        "problems",
        "sources",
        "night",
        "whole_day",
        "unfinished",
        "context",
        "window",
        "sessions",
        "days",
        "footer",
        "cards",
        "strength",
    }
    | _paths("strength", _PLANNER)
    | _paths("strength.letters[]", ("letter", "label", "text"))
    | _paths("strength.sessions[]", ("session", "due", "lifts"))
    | _paths("strength.lifts[]", _PLANNER_LIFT)
    | _paths("strength.lifts[].branches[]", ("letter", "kind", "reps", "goal", "cap"))
    | _paths("strength.dose", _PLANNER_DOSE)
    | _paths("strength.dose.none_lines[]", ("outcome", "text"))
    | _paths("strength.days[]", ("date", "card", "none", "base", "parts"))
    | _paths("strength.cutoffs[]", ("answer", "label", "low", "high"))
    | _paths("strength.context", _PLANNER_CONTEXT)
    | _paths("strength.context.kinds[]", ("kind", "label", "stop_from"))
    | _paths("strength.context.missed[]", ("tier", "rm", "letter", "kind", "reps", "goal"))
    | _paths("strength.texts", _PLANNER_TEXTS)
    | _paths("strength.micro", _MICRO)
    | _paths("strength.micro.timing", _MICRO_TIMING)
    | _paths("strength.micro.texts", _MICRO_TEXTS)
    | _paths("strength.micro.texts.speeds[]", ("speed", "label"))
    | _paths("strength.micro_items[]", _MICRO_ITEM)
    | _paths("cards[]", _CARD)
    | _paths("cards[].cutoffs[]", ("answer", "label", "low", "high"))
    | _paths("cards[].running", ("heads_up", "week_easy", "easy_answers", "lines"))
    | _paths("cards[].running.lines[]", ("outcome", "text"))
    | _paths("cards[].climbing", ("text", "quiet"))
    | _paths("cards[].strength", _STRENGTH)
    | _paths("cards[].strength.none_lines[]", ("outcome", "text"))
    | _paths("cards[].strength.planner", _CARD_PLANNER)
    | _paths("sources[]", ("source", "last_date", "command"))
    | _paths("night", ("date", "metrics", "garmin_hrv_status"))
    | _paths("night.metrics[]", _METRIC)
    | _paths("whole_day", ("date", "metrics"))
    | _paths("whole_day.metrics[]", _METRIC)
    | _paths("unfinished", ("date", "metrics"))
    | _paths("unfinished.metrics[]", _METRIC)
    | _paths("context[]", (*_CONTEXT, "rates"))
    | _paths("context[].rates[]", ("label", "on_flagged", "on_other"))
    | _paths("window", ("end", "items"))
    | _paths("window.items[]", _ITEM)
    | _paths("sessions[]", ("date", "sessions", "load", "load_text", "without_trimp"))
    | _paths("sessions[]", ("time_on_feet_text", "note"))
    | _paths("sessions[].sessions[]", _SESSION)
    | _paths("days[]", ("date", "metrics", "families"))
    | _paths("days[].metrics[]", _DAY_METRIC)
    | _paths("days[].families[]", ("label", "level"))
)


class SnapshotError(Exception):
    """The snapshot breaks the allowlist or a limit; nothing was sent."""


def local_iso(moment: datetime) -> str:
    """ISO 8601 with a UTC offset, so the phone can word it in its own time. A time without an
    offset is taken as the PC's local time; one with an offset keeps it."""
    aware = moment if moment.tzinfo is not None else moment.astimezone()
    return aware.isoformat(timespec="seconds")


def _night(block: dict | None) -> dict | None:
    if block is None:
        return None
    return {k: block[k] for k in ("date", "metrics", "garmin_hrv_status")}


def _whole_day(block: dict | None) -> dict | None:
    return None if block is None else {"date": block["date"], "metrics": block["metrics"]}


def _day_sessions(tables: views.Tables, day: pd.Timestamp) -> dict | None:
    found = views.day_sessions(tables, day)
    if found is None:
        return None
    sessions = [{key: s[key] for key in _SESSION} for s in found["sessions"]]
    return {**found, "sessions": sessions}


def _rounded(value):
    """Raw numbers to 2 decimals for the trip; the texts beside them are already rounded."""
    if isinstance(value, float):
        return round(value, NUMBER_DECIMALS)
    if isinstance(value, dict):
        return {key: _rounded(inner) for key, inner in value.items()}
    if isinstance(value, list):
        return [_rounded(inner) for inner in value]
    return value


def build_snapshot(
    tables: views.Tables,
    today,
    config: RecoveryConfig,
    *,
    published_at: datetime,
    garmin_fetched_at: datetime | None = None,
    problems: Iterable[str] = (),
    cards: list[dict] | None = None,
    strength: dict | None = None,
) -> dict:
    """The snapshot for `today` (the PC's date). `problems`: fixed texts for the phone about the
    run that published it, e.g. that fetching from Garmin failed. `cards`: the referee's plans
    for today and tomorrow; None leaves the key out, for a Worker deployed before M9.
    `strength`: the strength planner's block (M15); None leaves it out, for a Worker deployed
    before M15 and whenever `[strength] mode` is off."""
    today = pd.Timestamp(today).normalize()
    view = views.today_view(tables, today, config)
    days_with_sessions = (today, today - pd.Timedelta(days=1))
    extra = {} if cards is None else {"cards": cards}
    if strength is not None:
        extra["strength"] = strength
    return _rounded(
        {
            "schema": SCHEMA,
            "today": view["today"],
            "published_at": local_iso(published_at),
            "garmin_fetched_at": local_iso(garmin_fetched_at) if garmin_fetched_at else None,
            "problems": list(problems),
            "sources": [
                {key: row[key] for key in ("source", "last_date", "command")}
                for row in view["freshness"]
                if row["source"] in PHONE_SOURCES
            ],
            "night": _night(view["night"]),
            "whole_day": _whole_day(view["whole_day"]),
            "unfinished": {"date": view["today"], "metrics": view["unfinished"]},
            "context": view["context"],
            "window": {"end": view["window"]["end"], "items": view["window"]["items"]},
            "sessions": [
                found
                for found in (_day_sessions(tables, day) for day in days_with_sessions)
                if found is not None
            ],
            "days": views.recent_days(tables, today, config, DAYS),
            "footer": FOOTER,
        }
        | extra
    )


def key_paths(value, prefix: str = "") -> set[str]:
    """Every key in a JSON value, as `a.b[].c`."""
    found: set[str] = set()
    if isinstance(value, dict):
        for key, inner in value.items():
            path = f"{prefix}.{key}" if prefix else key
            found.add(path)
            found |= key_paths(inner, path)
    elif isinstance(value, list):
        for inner in value:
            found |= key_paths(inner, f"{prefix}[]")
    return found


def _check_limits(value, depth: int = 1) -> None:
    if isinstance(value, dict | list):
        if depth > MAX_DEPTH:
            raise SnapshotError(f"nested deeper than {MAX_DEPTH}")
        inner = value.values() if isinstance(value, dict) else value
        if isinstance(value, list) and len(value) > MAX_ITEMS:
            raise SnapshotError(f"a list longer than {MAX_ITEMS}")
        for item in inner:
            _check_limits(item, depth + 1)
    elif isinstance(value, str) and len(value) > MAX_STRING:
        raise SnapshotError(f"a text longer than {MAX_STRING} characters")


def encode(snapshot: dict) -> bytes:
    """The bytes to send. Refuses unknown keys (names only in the message), NaN and the limits."""
    unknown = key_paths(snapshot) - ALLOWED_PATHS
    if unknown:
        raise SnapshotError(f"keys outside the allowlist: {', '.join(sorted(unknown))}")
    _check_limits(snapshot)
    try:
        body = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except ValueError:
        raise SnapshotError("a number is not finite") from None
    data = body.encode("utf-8")
    if len(data) > MAX_BYTES:
        raise SnapshotError(f"{len(data)} bytes, more than {MAX_BYTES}")
    return data
