"""The referee's rules (M9 scope items 2–4, D58–D60): pure functions of the facts and settings.

Only facts a coach cannot see move anything: the morning check-in, the other discipline, Garmin's
phase, climbing and watch trends for strength. Running is never planned here (D57). The check-in
cut-offs are D43's, from the scale anchors, never a trailing "usual" (user, 2026-11-06).

Bump RULES_VERSION with any change to a rule, so stored cards stay separable by version.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from coach.features.recovery import JOURNAL_SCALES, SUBJECTIVE_HIGH, SUBJECTIVE_LOW
from coach.recommend import texts
from coach.recommend.settings import RefereeSettings

# 1: as approved (D57–D64). 2 (2026-11-06): a phase change makes a review due only when cards
# from before it exist. 3 (M15, D106): from the strength planner's switch date, the strength line
# is the planner's session and rung, and a review of the strength plans can be due. A card's
# version follows from its facts (`rules_version`), so cards before the switch stay version 2.
# 4 (D109, 2026-12-05): from the first day office micro-sessions are offered, the card adds a
# micro-session line on their days; the strength line itself is unchanged.
RULES_VERSION = 4
PLANNER_FROM = 3  # the first version whose strength line is the planner's
MICRO_FROM = 4  # the first version with office micro-sessions
WEEK_MIN_OBSERVED = 6  # as M8's weekly totals (D34): 6 of 7 days observed
EPSILON = 1e-9  # comparisons at a threshold count as reaching it (acceptance 1)


# --- the check-in -----------------------------------------------------------------------------


def cutoffs() -> list[dict]:
    """D43's cut-offs, as the phone receives them: an answer at or beyond one is past it."""
    return [
        {
            "answer": scale,
            "label": texts.SCALE_LABELS[scale],
            "low": SUBJECTIVE_LOW.get(scale),
            "high": SUBJECTIVE_HIGH.get(scale),
        }
        for scale in JOURNAL_SCALES
    ]


def is_past(cutoff: dict, value) -> bool:
    if not isinstance(value, int) or isinstance(value, bool):
        return False
    low, high = cutoff["low"], cutoff["high"]
    return (low is not None and value <= low) or (high is not None and value >= high)


def scales_past(answers: dict | None, cutoff_list: list[dict]) -> list[str]:
    """The scale answers past their cut-offs, named as on the card: `fatigue 4`."""
    if not answers:
        return []
    return [
        f"{c['label']} {answers[c['answer']]}"
        for c in cutoff_list
        if is_past(c, answers.get(c["answer"]))
    ]


def check_in_past_count(answers: dict) -> int:
    """Answers past a cut-off on one check-in: the five scales and any illness (as D43)."""
    count = len(scales_past(answers, cutoffs()))
    illness = answers.get("illness")
    return count + (1 if illness not in (None, "none") else 0)


# --- day series -------------------------------------------------------------------------------


def window(facts: dict, name: str, days: int, skip: int = 0) -> list:
    """`days` values of a day series, ending `skip` days before the card's date's eve."""
    values = facts["days"][name]
    end = len(values) - skip
    return values[max(0, end - days) : end]


def _count(values: list, wanted=True) -> int:
    return sum(1 for v in values if v == wanted)


def _known_sum(values: list) -> float:
    return float(sum(v for v in values if v is not None))


def card_day(facts: dict) -> date:
    return date.fromisoformat(facts["date"])


# --- Garmin's phase (D59) ---------------------------------------------------------------------


@dataclass(frozen=True)
class Phase:
    name: str  # base, build, peak, taper, race_week
    source: str  # recorded, race, default
    since: date | None
    steps: int | None  # None: no strength (race week)


def phase(facts: dict, s: RefereeSettings) -> Phase:
    day, race = card_day(facts), s.race_day()
    if race is not None:
        race_week_start = race - timedelta(days=s.race_week_days - 1)
        if race_week_start <= day <= race:
            return Phase("race_week", "race", None, None)
        if race - timedelta(days=s.taper_days) <= day < race_week_start:
            return Phase("taper", "race", None, s.steps_taper)
    recorded = facts.get("phase")
    if recorded and race is not None and day > race >= date.fromisoformat(recorded["since"]):
        recorded = None  # a phase from before the race ends with it
    if recorded:
        name = recorded["phase"]
        return Phase(name, "recorded", date.fromisoformat(recorded["since"]), _phase_steps(name, s))
    return Phase("base", "default", None, s.steps_base)


def _phase_steps(name: str, s: RefereeSettings) -> int:
    return {
        "base": s.steps_base,
        "build": s.steps_build,
        "peak": s.steps_peak,
        "taper": s.steps_taper,
    }[name]


# --- causes that add strength steps -----------------------------------------------------------


@dataclass(frozen=True)
class Cause:
    status: str  # fires, quiet, unknown
    part: str | None = None  # the card's line when it fires
    steps: int = 0


def running_up(facts: dict, s: RefereeSettings) -> Cause:
    """Running load in the 7 days before ≥ ratio × the weekly average of the weeks before them,
    and at least `running_up_min` more."""
    weeks = s.running_up_weeks
    last_observed = window(facts, "observed", 7)
    before_observed = window(facts, "observed", 7 * weeks, skip=7)
    if _count(last_observed) < WEEK_MIN_OBSERVED or _count(before_observed) < (
        WEEK_MIN_OBSERVED * weeks
    ):
        return Cause("unknown")
    load_7 = _known_sum(window(facts, "run_load", 7))
    average = _known_sum(window(facts, "run_load", 7 * weeks, skip=7)) / weeks
    if load_7 + EPSILON < s.running_up_ratio * average or load_7 - average + EPSILON < (
        s.running_up_min
    ):
        return Cause("quiet")
    time_7 = _known_sum(window(facts, "run_s", 7))
    time_average = _known_sum(window(facts, "run_s", 7 * weeks, skip=7)) / weeks
    part = texts.running_up_part(load_7, time_7, average, time_average, weeks, s.steps_running_up)
    return Cause("fires", part, s.steps_running_up)


def watch(facts: dict, s: RefereeSettings) -> Cause:
    """HRV or resting-HR trend sustained on ≥ `watch_sustained_days` of the 7 days before, or
    HRV and resting HR together strong on ≥ `watch_strong_days`. One step, whichever fires."""
    hrv = window(facts, "hrv_sustained", 7)
    rhr = window(facts, "rhr_sustained", 7)
    autonomic = window(facts, "autonomic", 7)
    if all(v is None for v in (*hrv, *rhr, *autonomic)):
        return Cause("unknown")
    found = []
    for kind, values in (("hrv", hrv), ("rhr", rhr)):
        days = _count(values)
        if days >= s.watch_sustained_days:
            found.append((kind, days))
    strong = _count(autonomic, "strong")
    if strong >= s.watch_strong_days:
        found.append(("strong", strong))
    if not found:
        return Cause("quiet")
    return Cause("fires", texts.watch_part(found, s.steps_watch), s.steps_watch)


def check_in_stretch(facts: dict, s: RefereeSettings) -> Cause:
    """≥ `check_ins_past` check-ins in the 7 days before past at least one cut-off: a hard
    stretch, not one day. Days without a check-in count as nothing past."""
    values = window(facts, "check_in", 7)
    count = sum(1 for v in values if v is not None and v >= 1)
    if count < s.check_ins_past:
        return Cause("quiet")
    return Cause("fires", texts.check_ins_part(count, s.steps_check_ins), s.steps_check_ins)


# --- running (D58) ----------------------------------------------------------------------------


def week_easy_day(facts: dict) -> date | None:
    """The latest illness below the neck earlier in the card's Monday-to-Sunday week: "no
    training today, and the rest of this week easy" still holds on the days after it."""
    day = card_day(facts)
    earlier = day.weekday()  # days of this week before the card's date
    if not earlier:
        return None
    values = window(facts, "illness", earlier)
    for back, value in enumerate(reversed(values), start=1):
        if value == "below_neck_or_fever":
            return day - timedelta(days=back)
    return None


def heads_up(facts: dict, s: RefereeSettings) -> str:
    """The single-run limit (Frandsen et al. 2025), by time and by distance: a heads-up only."""
    longest_s = max((v for v in window(facts, "longest_s", s.run_days) if v is not None), default=0)
    longest_m = max((v for v in window(facts, "longest_m", s.run_days) if v is not None), default=0)
    if not longest_s:
        return texts.no_run_heads_up(s.run_days)
    return texts.heads_up(float(longest_s), float(longest_m), s.run_step, s.run_days)


def heads_up_limits(facts: dict, s: RefereeSettings) -> tuple[float | None, float | None]:
    """The time (s) and distance (m) above which a run is more than `run_step` over the
    longest of the last `run_days` days; None without a run."""
    longest_s = max((v for v in window(facts, "longest_s", s.run_days) if v is not None), default=0)
    longest_m = max((v for v in window(facts, "longest_m", s.run_days) if v is not None), default=0)
    factor = 1 + s.run_step
    return (longest_s * factor or None, longest_m * factor or None)


# --- climbing (D60) ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Climb:
    so_far: float
    target: float | None
    average: float | None
    held: str | None
    behind: bool
    far: bool
    weeks: list  # the full weeks before, newest first; None without enough watch days


def _hold(facts: dict) -> str | None:
    if any(v not in (None, "none") for v in window(facts, "illness", 7)):
        return "illness in the last 7 days"
    injury = next((v for v in reversed(window(facts, "injury_running", 7)) if v is not None), None)
    if injury == "limits":
        return "an injury limits running"
    if injury == "prevents":
        return "an injury prevents running"
    return None


def climb(facts: dict, s: RefereeSettings) -> Climb:
    """The week's climb on foot against the average of the last full weeks + a step, up to a
    ceiling; the target holds instead of rising after illness and under a running injury."""
    day = card_day(facts)
    earlier = day.weekday()
    so_far = _known_sum(window(facts, "climb_m", earlier)) if earlier else 0.0
    weeks = []
    for number in range(s.climb_weeks):
        skip = earlier + 7 * number
        observed = window(facts, "observed", 7, skip=skip)
        enough = len(observed) == 7 and _count(observed) >= WEEK_MIN_OBSERVED
        weeks.append(_known_sum(window(facts, "climb_m", 7, skip=skip)) if enough else None)
    known = [w for w in weeks if w is not None]
    if len(known) < s.climb_min_weeks:
        return Climb(so_far, None, None, None, False, False, weeks)
    average = sum(known) / len(known)
    held = _hold(facts)
    target = min(average + (0.0 if held else s.climb_step_m), s.climb_peak_m)
    behind = so_far < target
    far = (
        behind and earlier >= s.climb_far_weekday and target - so_far >= s.climb_far_share * target
    )
    return Climb(so_far, target, average, held, behind, far, weeks)


# --- reviews (D64) ----------------------------------------------------------------------------


def review_due(facts: dict, s: RefereeSettings) -> str | None:
    """Why a review is due on the card's date, or None: after 4 and 12 weeks of cards and at each
    recorded Garmin phase change, until a review is done."""
    day = card_day(facts)
    last_review = facts.get("last_review")
    reviewed = date.fromisoformat(last_review) if last_review else None
    first = facts.get("first_card")
    if first:
        for weeks in sorted(s.review_weeks, reverse=True):
            due = date.fromisoformat(first) + timedelta(weeks=weeks)
            if day >= due and (reviewed is None or reviewed < due):
                return f"{weeks} weeks of cards"
    changed = facts.get("last_phase_change")
    if not changed:
        return None
    change = date.fromisoformat(changed)
    # Only when cards from before the change exist: a phase recorded at the start leaves nothing
    # to review (rules version 2, 2026-11-06).
    before = first is not None and date.fromisoformat(first) < change
    if before and (reviewed is None or reviewed < change):
        return "Garmin's phase changed"
    return None


# --- the strength planner (M15, D106) ---------------------------------------------------------


def rules_version(facts: dict) -> int:
    """The rules a card is made under: 3 once the strength planner's switch has come by the
    card's date (its facts then carry the planner's session), 4 from the first day office
    micro-sessions were offered (D109), else 2."""
    planner = facts.get("strength")
    if not planner:
        return 2
    start = planner.get("micro_from")
    if start and card_day(facts) >= date.fromisoformat(start):
        return MICRO_FROM
    return PLANNER_FROM


def strength_review_due(facts: dict) -> str | None:
    """Why a review of the strength plans is due on the card's date, or None (D105): 4 and 12
    weeks after the switch (`review_weeks`), and at each Garmin phase change recorded after it,
    until `coach strength review` is run."""
    planner = facts.get("strength")
    if not planner:
        return None
    day = card_day(facts)
    switch = date.fromisoformat(planner["switch_date"])
    last = planner.get("last_review")
    reviewed = date.fromisoformat(last) if last else None
    for weeks in sorted(planner["review_weeks"], reverse=True):
        due = switch + timedelta(weeks=weeks)
        if day >= due and (reviewed is None or reviewed < due):
            return f"{weeks} weeks since the switch"
    changed = facts.get("last_phase_change")
    if changed:
        change = date.fromisoformat(changed)
        if switch < change <= day and (reviewed is None or reviewed < change):
            return "Garmin's phase changed"
    return None
