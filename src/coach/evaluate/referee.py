"""The referee's cards against the next-day answers, note version 3 (M12, D79-D86, D106).

Every rule here is fixed in `docs/preregistration/m12.md`, committed before anything related a
card to what followed it on real data. Constants, not settings: a change is a new version of the
note, with a date and a reason. Layout is free; the figures, the rules and the fixed texts are
not.

- The card judged is the card of record (B10, D62), against the next morning's answers as given
  that morning: how yesterday's training felt, and how it compared with the card (D80, D81).
- Only training days done as the card said read its amounts. Two readings per finished 12-week
  stretch: the share that felt too much and the share that felt too light, each with a 90 % range
  from resampling whole weeks, against the user's limits (D82). Everything else is counts.
- Finished stretches are stored in the evaluation record the first time they are shown, and shown
  as stored from then on (D84, `evaluate.frozen`).
- From the strength planner's switch (rules version 3, D106) the strength line is the planner's
  rung, a check reads the app's own strength log, and a stretch that holds more than one rules
  version adds its counts by version beside the reading, which stays over the whole stretch.

`coach referee evaluate` reads the record and the processed tables and writes only to the
evaluation record. It feeds nothing into the referee and never reaches the phone (D86). It shows
what was seen together; it does not show what a card did, since cards were not given at random.
"""

from __future__ import annotations

import json
import textwrap
from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
import pandas as pd

from coach.analysis import views
from coach.analysis.deviations import FOOTER
from coach.analysis.nutrition_review import round_half_away
from coach.analysis.views import Tables
from coach.evaluate.frozen import EvaluationStore
from coach.features.config import WORKING_SET_TYPES
from coach.journal.questions import fields
from coach.recommend import card as cards
from coach.recommend import rules
from coach.recommend.settings import RefereeSettings
from coach.recommend.store import OfRecord

REFEREE_EVAL_NOTE_VERSION = 3

# Section 5.
QUESTIONS_FROM = 3  # the questions version with "compared with the card"
STRETCH_WEEKS = 12
# Section 6.
MIN_DAYS = 30
RESAMPLES = 2000
SEED = 20261107  # reading r of stretch s uses SEED + 10 s + r
PERCENTILES = (5, 95)


@dataclass(frozen=True)
class Limit:
    r: int
    name: str  # as the report names the reading
    felt: str  # the `yesterday_training` code it counts
    percent: float  # the limit (question 2)


LIMITS = (Limit(1, "too much", "too_much", 10.0), Limit(2, "too light", "too_light", 20.0))
LIMITS_TEXT = "too much 1 in 10, too light 1 in 5"
MORE_OFTEN = "more often than your limit"
NOT_CLEARLY = "not clearly above your limit"

# Section 11, when data is missing.
NO_CARDS = "No referee cards yet. `coach today` makes one."
NO_STRETCH = (
    "No stretch yet: stretches start with the first full week whose next-day answers can all "
    'include the question "compared with the card".'
)
NO_CHECK_INS = "No check-ins synced."
NO_WORKOUT_NAMES = "no workout names: run `coach rebuild`"
NO_MF_EXPORT = "no MacroFactor workout export"
NO_STRENGTH_LOG = "no sets in the app's strength log yet (`coach rebuild` writes it)"
NO_SESSIONS = "no sessions: run `coach rebuild`"  # R-choice: session_load is not in the note's list

FOOTER_LINES = (
    "Each card is judged against your own next-day answers, as given that morning.",
    "Only days done as the card said read its amounts; on the others, the day was not the card's.",
    "The card never adds training: too light on a day it changed nothing is about the plans it "
    "starts from (Garmin's, and MacroFactor's or, from rules version 3, the strength planner's).",
    "Lighter cards come on harder days, so the mornings after them are not compared here.",
    'A reading needs 30 days done as the card said in a finished 12-week stretch; "more often '
    'than your limit" needs the whole 90 % range above it.',
    "A reading changes no setting: try `coach referee replay` first, then record a dated change "
    "with `coach referee note`.",
    FOOTER,
)

# Section 9: the replay's fixed text.
REPLAY_LAST = "This shows where the two cards differ, not how the other card would have felt."

# Section 1: the running line in four classes, and the strength line.
NO_TRAINING, NO_RUNNING, EASY_ONLY, AS_IS = "no training", "no running", "easy only", "as is"
RUNNING_CLASS = {
    "no_training": NO_TRAINING,
    "no_running": NO_RUNNING,
    "easy_illness": EASY_ONLY,
    "easy_injury": EASY_ONLY,
    "easy_week": EASY_ONLY,
    "easy_answers": EASY_ONLY,
    "no_check_in": AS_IS,
    "one_answer": AS_IS,
    "as_is": AS_IS,
}
RUNNING_LEVEL = {NO_TRAINING: 0, NO_RUNNING: 1, EASY_ONLY: 2, AS_IS: 3}  # lower is lighter
NONE = "none"
# Section 1 (version 3): from this rules version the strength line is the planner's rung.
RUNG_FROM_VERSION = 3
# Section 1 (version 3): the letters each rung allows (D100), rung 0 to 4.
RUNG_LETTERS = (
    frozenset(("easy", "middle", "hard")),
    frozenset(("easy", "middle")),
    frozenset(("easy", "middle")),
    frozenset(("easy",)),
    frozenset(("easy",)),
)
RUN_GROUPS = ("run", "trail_run")
STRENGTH_GROUP = "strength"
# Section 1 (version 2): a short walk counts as no session.
SHORT_WALK_TYPE = "walking"
SHORT_WALK_S = 3600.0  # under 60 minutes
# Section 1 (version 2): a strength session's TRIMP is high above the 80th percentile of the
# strength sessions' TRIMP in the 60 days before, with at least 10 of them.
HIGH_TRIMP_DAYS = 60
HIGH_TRIMP_PERCENTILE = 80
HIGH_TRIMP_MIN = 10
NEAR_DAYS = 7  # section 8: the days before a new answer

# `day_held` (section 3).
DAY_HELD = (
    RUN_STRENGTH_AND_OTHER,
    RUN_AND_STRENGTH,
    RUN_AND_OTHER,
    STRENGTH_AND_OTHER,
    RUN_ONLY,
    STRENGTH_ONLY,
    OTHER_ONLY,
    NOTHING,
) = (
    "run, strength and other",
    "run and strength",
    "run and other",
    "strength and other",
    "run only",
    "strength only",
    "other only",
    "nothing recorded or short walks only",
)

# The answers (questions.json), and the count columns.
FELT = ("too_much", "about_right", "too_light")  # a training day's answers, in column order
TRAINING_FELT = frozenset(FELT)
VS_CARD = ("as_said", "more", "less", "not_seen")
NO_ANSWER = "no_answer"
VS_CARD_ROWS = {
    "as_said": "as it said",
    "more": "more than it said",
    "less": "less than it said",
    "not_seen": "didn't see the card",
    NO_ANSWER: "no answer",
}
STRENGTH_ROWS = {"0": "as MacroFactor plans", "1": "1 step", "2+": "2 or more", NONE: "none"}
# Count 2's rows, named for the rules versions of the rows counted (version 3, section 7).
STRENGTH_ROWS_RUNG = {
    "0": "rung 0, as planned",
    "1": "rung 1",
    "2+": "rung 2 or more",
    NONE: "none",
}
STRENGTH_ROWS_BOTH = {"0": "0, as planned", "1": "1", "2+": "2 or more", NONE: "none"}
RUNNING_ROWS = {"as is": "as is", "easy only": "easy only", "off": "no running or no training"}
NEW_ILLNESS = ("above_neck", "below_neck_or_fever")
LIMITING_INJURY = ("limits", "prevents")
RPE_HARD = 5  # session RPE 5 is "hard" (the post-session scale's anchor)


# --- small helpers ----------------------------------------------------------------------------


def day_text(day) -> str:
    day = pd.Timestamp(day)
    return f"{day:%a} {day.day} {day:%b %Y}"


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _value(value):
    """A table value as plain Python: None for any missing value."""
    if value is None or value is pd.NA:
        return None
    if isinstance(value, float) and np.isnan(value):
        return None
    return value.item() if hasattr(value, "item") else value


def _dates(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series).dt.normalize().dt.date


def _percent(value: float) -> float | None:
    return round_half_away(100 * value, 1)


def option_texts(field_id: str) -> dict[str, str]:
    """The answers' option texts (questions.json)."""
    field = next(f for f in fields("morning") if f["id"] == field_id)
    return {o["code"]: o["text"] for o in field["options"]}


def normalized(figures: dict) -> dict:
    """As stored and read back (JSON), so today's figures compare equal with stored ones."""
    return json.loads(json.dumps(figures, sort_keys=True))


# --- the answers, as given (section 1) --------------------------------------------------------


# The answers M12 reads from a check-in (a column missing from older tables reads as no answer).
ANSWER_COLUMNS = (
    "yesterday_training",
    "yesterday_vs_card",
    "illness",
    "injury_running",
    "injury_strength",
)


@dataclass(frozen=True)
class NextDay:
    """D's next-day answers: the check-in of D+1, as given that morning."""

    felt: str | None
    vs_card: str | None


def as_given(journal: pd.DataFrame | None) -> dict[date, dict]:
    """Entry date → the `journal_morning` row, for rows submitted on their own date. The table
    keeps the latest entry per date, so a date whose latest entry came on a later day is left
    out: an answer given later is a different measure."""
    if journal is None or journal.empty:
        return {}
    latest = journal.sort_values("submitted_at_utc", kind="stable").drop_duplicates(
        "entry_date", keep="last"
    )
    entry = _dates(latest["entry_date"])
    submitted = _dates(latest["submitted_local"])
    keep = (entry == submitted).to_numpy()
    columns = [name for name in ANSWER_COLUMNS if name in latest.columns]
    out = {}
    for day, (_, row) in zip(entry[keep], latest[keep].iterrows(), strict=True):
        found = dict.fromkeys(ANSWER_COLUMNS)
        found.update({name: _value(row[name]) for name in columns})
        out[day] = found
    return out


def next_day_answers(journal: pd.DataFrame | None) -> dict[date, NextDay]:
    """Card date D → its next-day answers, when D+1's check-in is as given."""
    found = {}
    for day, row in as_given(journal).items():
        found[day - timedelta(days=1)] = NextDay(
            row.get("yesterday_training"), row.get("yesterday_vs_card")
        )
    return found


def first_answer_date(journal: pd.DataFrame | None) -> date | None:
    """X (section 5): the earliest submission date of a row with questions version 3 or more."""
    if journal is None or journal.empty or "questions_version" not in journal:
        return None
    rows = journal[journal["questions_version"] >= QUESTIONS_FROM]
    if rows.empty:
        return None
    return pd.Timestamp(rows["submitted_local"].min()).date()


def eval_from_for(first_answer: date) -> date:
    """The first Monday M with M ≥ X − 1 day: Monday M's card is answered on M + 1."""
    day = first_answer - timedelta(days=1)
    return day + timedelta(days=(7 - day.weekday()) % 7)


# --- lines of a card --------------------------------------------------------------------------


def running_class(resolved: dict) -> str:
    return RUNNING_CLASS[resolved["running"]["outcome"]]


def strength_line(resolved: dict, rules_version: int) -> str | int:
    """None, or the steps (rules version 2 or earlier) or the planner's rung (version 3 on)."""
    strength = resolved["strength"]
    if strength["none"]:
        return NONE
    return int(strength["rung" if rules_version >= RUNG_FROM_VERSION else "steps"])


def _strength_weight(line) -> float:
    """More steps (or a higher rung) is lighter; none is the lightest."""
    return float("inf") if line == NONE else float(line)


def direction(old: dict, new: dict, rules_version: int) -> str:
    """Section 9: how the replayed card `new` compares with the stored card `old`, both made
    under `rules_version`."""
    run_old, run_new = RUNNING_LEVEL[running_class(old)], RUNNING_LEVEL[running_class(new)]
    str_old = _strength_weight(strength_line(old, rules_version))
    str_new = _strength_weight(strength_line(new, rules_version))
    lighter = run_new < run_old or str_new > str_old
    heavier = run_new > run_old or str_new < str_old
    if lighter and heavier:
        return "mixed"
    if lighter:
        return "lighter"
    if heavier:
        return "heavier"
    return "other lines only"


# --- the rows (section 3) and the facts the checks need (section 4) ---------------------------


ROW_COLUMNS = (
    "date",
    "rules_version",
    "running",
    "strength",
    "heads_up_s",
    "heads_up_m",
    "hill_suggestion",
    "climb_target_m",
    "check_in",
    "runs",
    "strength_sessions",
    "other_sessions",
    "day_held",
    "watch_day",
    "answered",
    "felt",
    "vs_card",
    # For the checks, from today's tables (never stored).
    "swap",
    "rpe_hard",
    "rpe_known",
    "hills_run",
    "past_heads_up",
    "mf_workout",
    "not_exported",
    "to_failure",
    "log_sets",
    "log_harder",
    "log_past",
)


@dataclass(frozen=True)
class DayFacts:
    """What the tables hold, by date: the inputs of the rows and the checks."""

    sessions: dict[date, pd.DataFrame]
    observed: dict[date, bool]
    names: dict[int, set[str]] | None  # activity id → workout names (casefolded); None: no table
    mf_dates: set[date] | None  # dates with a MacroFactor workout; None: no export
    mf_last: date | None
    failure_dates: set[date]
    has_sessions: bool
    high_trimp_dates: set[date]  # dates of a high-TRIMP strength session (section 1)
    # The app's log (version 3): date → (letter, past the day's limit) per set; None: no table.
    log_sets: dict[date, list[tuple[str, bool]]] | None = None


def main_sessions(sessions: pd.DataFrame) -> pd.DataFrame:
    """`session_load` without office micro-sessions (D109): this note counts the strength line's
    sessions; a micro-session has its own line on the card and stays out of these counts."""
    if "micro_session" not in sessions:
        return sessions
    micro = sessions["micro_session"].astype("boolean").fillna(False).to_numpy(dtype=bool)
    return sessions[~micro]


def without_short_walks(sessions: pd.DataFrame) -> pd.DataFrame:
    """`session_load` without its short walks, which count as no session (section 1)."""
    walk = (sessions["activity_type"] == SHORT_WALK_TYPE) & (sessions["duration_s"] < SHORT_WALK_S)
    return sessions[~walk.fillna(False).to_numpy(dtype=bool)]


def high_trimp_dates(sessions: pd.DataFrame) -> set[date]:
    """The dates of strength sessions whose TRIMP is above the 80th percentile of the strength
    sessions' TRIMP dated in the 60 days before, when at least 10 of them have one (section 1)."""
    strength = sessions[(sessions["sport_group"] == STRENGTH_GROUP).fillna(False).to_numpy(bool)]
    strength = strength[strength["trimp"].notna().to_numpy()]
    days = np.array(list(_dates(strength["date"])), dtype="datetime64[D]")
    values = strength["trimp"].astype(float).to_numpy()
    order = np.argsort(days, kind="stable")
    days, values = days[order], values[order]
    found: set[date] = set()
    for day, value in zip(days, values, strict=True):
        start = np.searchsorted(days, day - np.timedelta64(HIGH_TRIMP_DAYS, "D"), side="left")
        before = values[start : np.searchsorted(days, day, side="left")]
        if len(before) >= HIGH_TRIMP_MIN and value > np.percentile(before, HIGH_TRIMP_PERCENTILE):
            found.add(day.astype(object))
    return found


def day_facts(tables: Tables) -> DayFacts:
    sessions = tables.get("session_load")
    by_date: dict[date, pd.DataFrame] = {}
    strong: set[date] = set()
    if sessions is not None:
        sessions = main_sessions(sessions)
        strong = high_trimp_dates(sessions)
        counted = without_short_walks(sessions)
        for day, part in counted.groupby(_dates(counted["date"])):
            by_date[day] = part
    daily = tables.get("daily_load")
    observed = {}
    if daily is not None:
        observed = dict(
            zip(_dates(daily["date"]), daily["observed"].fillna(False).astype(bool), strict=True)
        )
    workouts = tables.get("activity_workouts")
    names = None
    if workouts is not None:
        names = {}
        keys = workouts["workout_name"].astype("string").str.strip().str.casefold()
        for activity, key in zip(workouts["activity_id"], keys, strict=True):
            if _value(activity) is not None and _value(key) is not None:
                names.setdefault(int(activity), set()).add(key)
    mf = tables.get("mf_workouts")
    mf_dates = set(_dates(mf["date"])) if mf is not None else None
    sets = tables.get("mf_sets")
    failure: set[date] = set()
    if sets is not None:
        working = sets[sets["set_type"].isin(WORKING_SET_TYPES)]
        to_failure = (working["set_type"] == "failure") | (working["rir"] == 0)
        failure = set(_dates(working.loc[to_failure.fillna(False).to_numpy(), "date"]))
    return DayFacts(
        by_date,
        observed,
        names,
        mf_dates,
        max(mf_dates) if mf_dates else None,
        failure,
        sessions is not None,
        strong,
        log_sets(tables.get("strength_log")),
    )


def log_sets(log: pd.DataFrame | None) -> dict[date, list[tuple[str, bool]]] | None:
    """The app's log by date (section 1, version 3): each set's letter, and whether it is past the
    day's limit (an extra set, or a follow-up with `counted` false). None without the table.
    Main sessions only: micro-sessions' sets (D109) are not the strength line's."""
    if log is None:
        return None
    if "entry_type" in log:
        log = log[(log["entry_type"].astype("string") != "micro").fillna(True).to_numpy(bool)]
    out: dict[date, list[tuple[str, bool]]] = {}
    for day, letter, kind, counted in zip(
        _dates(log["date"]), log["letter"], log["kind"], log["counted"], strict=True
    ):
        past = _value(kind) == "extra" or (_value(kind) == "follow" and _value(counted) is False)
        out.setdefault(day, []).append((_value(letter), past))
    return out


def _named(runs: pd.DataFrame, names: dict[int, set[str]] | None, workout: str) -> bool | None:
    if names is None:
        return None
    wanted = workout.strip().casefold()
    return any(
        wanted in names.get(int(a), set()) for a in runs["activity_id"] if _value(a) is not None
    )


def _past(runs: pd.DataFrame, limit_s: float | None, limit_m: float | None) -> bool:
    if limit_s is None:
        return False
    for _, run in runs.iterrows():
        duration, distance = _value(run.get("duration_s")), _value(run.get("distance_m"))
        if duration is not None and duration > limit_s:
            return True
        if limit_m is not None and distance is not None and distance > limit_m:
            return True
    return False


_HELD = {
    (True, True, True): RUN_STRENGTH_AND_OTHER,
    (True, True, False): RUN_AND_STRENGTH,
    (True, False, True): RUN_AND_OTHER,
    (False, True, True): STRENGTH_AND_OTHER,
    (True, False, False): RUN_ONLY,
    (False, True, False): STRENGTH_ONLY,
    (False, False, True): OTHER_ONLY,
    (False, False, False): NOTHING,
}


def _day_held(runs: int, strength: int, other: int) -> str:
    return _HELD[(runs > 0, strength > 0, other > 0)]


def card_row(day: date, record: OfRecord, facts: DayFacts, answers: NextDay | None) -> dict:
    card, resolved = record.card, record.resolved
    settings = RefereeSettings.from_dict(card.settings)
    climb = rules.climb(card.facts, settings)
    heads_s, heads_m = rules.heads_up_limits(card.facts, settings)
    outcome = resolved["running"]["outcome"]
    sessions = facts.sessions.get(day)
    if sessions is None:
        sessions = pd.DataFrame(columns=["sport_group", "activity_id", "srpe"])
    runs = sessions[sessions["sport_group"].isin(RUN_GROUPS)]
    strength = sessions[sessions["sport_group"] == STRENGTH_GROUP]
    other = len(sessions) - len(runs) - len(strength)
    srpe = [v for v in (_value(x) for x in runs["srpe"]) if v is not None]
    line = strength_line(resolved, card.rules_version)
    mf_workout = None if facts.mf_dates is None else day in facts.mf_dates
    logged = (facts.log_sets or {}).get(day, [])
    allowed = RUNG_LETTERS[min(int(line), 4)] if line != NONE else frozenset()
    return {
        "date": day,
        "rules_version": card.rules_version,
        "running": running_class(resolved),
        "strength": line,
        "heads_up_s": heads_s,
        "heads_up_m": heads_m,
        "hill_suggestion": bool(
            outcome in cards.SUGGEST_HILLS and climb.target is not None and climb.behind
        ),
        "climb_target_m": climb.target,
        "check_in": record.check_in is not None,
        "runs": len(runs),
        "strength_sessions": len(strength),
        "other_sessions": other,
        "day_held": _day_held(len(runs), len(strength), other),
        "watch_day": facts.observed.get(day, False),
        "answered": answers is not None,
        "felt": answers.felt if answers else None,
        "vs_card": answers.vs_card if answers else None,
        "swap": _named(runs, facts.names, settings.easy_workout),
        "rpe_hard": any(v >= RPE_HARD for v in srpe),
        "rpe_known": bool(srpe),
        "hills_run": _named(runs, facts.names, settings.hills_workout),
        "past_heads_up": _past(runs, heads_s, heads_m),
        "mf_workout": mf_workout,
        "not_exported": facts.mf_last is not None and day > facts.mf_last,
        "to_failure": day in facts.failure_dates,
        "log_sets": bool(logged),
        "log_harder": any(letter not in allowed for letter, _past in logged),
        "log_past": any(past for _letter, past in logged),
    }


def card_rows(
    records: dict[str, OfRecord], tables: Tables, first: date, last: date
) -> pd.DataFrame:
    """One row per card date first .. last with a card of record (section 3)."""
    facts = day_facts(tables)
    answers = next_day_answers(tables.get("journal_morning"))
    rows = []
    for key, record in records.items():
        day = date.fromisoformat(key)
        if first <= day <= last:
            rows.append(card_row(day, record, facts, answers.get(day)))
    frame = pd.DataFrame(rows, columns=list(ROW_COLUMNS))
    return frame.astype({"date": "object"})


# --- stretches (section 5) --------------------------------------------------------------------


@dataclass(frozen=True)
class Span:
    s: int
    first: date  # a Monday
    last: date  # the Sunday 12 weeks on

    @property
    def finishes_on(self) -> date:
        """The Tuesday after its last Sunday: no next-day answer of its days can still count."""
        return self.last + timedelta(days=2)

    def finished(self, today: date) -> bool:
        return today >= self.finishes_on


def span(eval_from: date, s: int) -> Span:
    first = eval_from + timedelta(weeks=STRETCH_WEEKS * (s - 1))
    return Span(s, first, first + timedelta(weeks=STRETCH_WEEKS, days=-1))


def shown_spans(eval_from: date, today: date) -> list[Span]:
    """Every stretch from 1 up to the one holding yesterday's date."""
    yesterday = today - timedelta(days=1)
    if yesterday < eval_from:
        return []
    count = (yesterday - eval_from).days // (7 * STRETCH_WEEKS) + 1
    return [span(eval_from, s) for s in range(1, count + 1)]


# --- readings (section 6) and counts (section 7) ----------------------------------------------


def done_as_said(part: pd.DataFrame) -> pd.DataFrame:
    """Training days (felt too light, about right or too much) answered "as it said"."""
    training = part["felt"].isin(TRAINING_FELT)
    return part[(training & (part["vs_card"] == "as_said")).to_numpy()]


def resampled_range(seed: int, counted: np.ndarray, days: np.ndarray) -> tuple[float, float]:
    """5th and 95th percentiles (%) of the share over 2,000 resamples of whole weeks: each draws
    m of the m weeks with repeats (`rng.integers(0, m, size=m)`), a week drawn twice counting
    twice. Every week holds a day, so no resample is empty."""
    m = len(days)
    rng = np.random.default_rng(seed)
    shares = np.empty(RESAMPLES)
    for i in range(RESAMPLES):
        draws = np.bincount(rng.integers(0, m, size=m), minlength=m)
        shares[i] = float(draws @ counted) / float(draws @ days)
    low, high = np.percentile(shares, PERCENTILES)
    return _percent(low), _percent(high)


def reading(s: int, limit: Limit, done: pd.DataFrame) -> dict:
    """One reading of a finished stretch: counted, days, share, range and what it reads."""
    days = len(done)
    counted = int((done["felt"] == limit.felt).sum())
    found = {"r": limit.r, "counted": counted, "days": days}
    if days < MIN_DAYS:
        too_few = f"too few ({days} days)"
        return found | {"share": None, "low": None, "high": None, "reading": too_few}
    weeks = done["date"].map(monday)
    by_week = pd.DataFrame({"week": weeks, "hit": done["felt"] == limit.felt}).groupby("week")
    counts = by_week["hit"].sum().to_numpy(dtype="float64")
    sizes = by_week["hit"].size().to_numpy(dtype="float64")
    low, high = resampled_range(SEED + 10 * s + limit.r, counts, sizes)
    share = _percent(counted / days)
    text = MORE_OFTEN if low > limit.percent else NOT_CLEARLY
    return found | {"share": share, "low": low, "high": high, "reading": text}


def _felt_counts(part: pd.DataFrame) -> list[int]:
    return [int((part["felt"] == code).sum()) for code in FELT]


def _strength_key(line) -> str:
    if line == NONE:
        return NONE
    return "2+" if int(line) >= 2 else str(int(line))


def _running_key(line: str) -> str:
    return {AS_IS: "as is", EASY_ONLY: "easy only"}.get(line, "off")


def counts(part: pd.DataFrame) -> dict:
    """Counts 1-5 of section 7, for every stretch, finished or so far."""
    training = part[part["felt"].isin(TRAINING_FELT).to_numpy()]
    vs_card = training["vs_card"].where(training["vs_card"].isin(VS_CARD), NO_ANSWER)
    done = done_as_said(part)
    with_strength = done[(done["strength_sessions"] > 0).to_numpy()]
    with_run = done[(done["runs"] > 0).to_numpy()]
    strength_keys = with_strength["strength"].map(_strength_key)
    running_keys = with_run["running"].map(_running_key)
    answered = int(part["answered"].sum())
    return {
        "coverage": {
            "cards": len(part),
            "check_in": int(part["check_in"].sum()),
            "answered": answered,
            "missing": len(part) - answered,
        },
        "vs_card": {k: _felt_counts(training[(vs_card == k).to_numpy()]) for k in VS_CARD_ROWS},
        "strength": {
            k: _felt_counts(with_strength[(strength_keys == k).to_numpy()]) for k in STRENGTH_ROWS
        },
        "running": {
            k: _felt_counts(with_run[(running_keys == k).to_numpy()]) for k in RUNNING_ROWS
        },
        "day": {k: _felt_counts(done[(done["day_held"] == k).to_numpy()]) for k in DAY_HELD},
    }


def by_version(part: pd.DataFrame) -> dict | None:
    """Count 6 (version 3): counts 1-5 for each rules version's rows on their own, with their
    first and last date, when the stretch holds more than one version. None otherwise."""
    versions = sorted({int(v) for v in part["rules_version"]})
    if len(versions) < 2:
        return None
    out = {}
    for version in versions:
        rows = part[(part["rules_version"] == version).to_numpy()]
        out[str(version)] = {
            "first": min(rows["date"]).isoformat(),
            "last": max(rows["date"]).isoformat(),
            "counts": counts(rows),
        }
    return out


def figures(s: int, part: pd.DataFrame, finished: bool) -> dict:
    """What a stretch shows and, once finished, stores: its counts, with more than one rules
    version its counts by version, and, finished, its readings over the whole stretch."""
    found = {"counts": counts(part)}
    versions = by_version(part)
    if versions is not None:
        found["by_version"] = versions
    if finished:
        done = done_as_said(part)
        found["readings"] = [reading(s, limit, done) for limit in LIMITS]
    return normalized(found)


# --- checks from data (section 4), counts only, never stored ----------------------------------


def _kept(part: pd.DataFrame, column: str | None) -> tuple[int, int, int, int]:
    """(days, kept, not kept, can't tell) for days whose line rules a kind of session out."""
    if column is None:
        sessions = part["runs"] + part["strength_sessions"] + part["other_sessions"]
    else:
        sessions = part[column]
    some = (sessions > 0).to_numpy()
    watch = part["watch_day"].to_numpy(dtype=bool)
    return len(part), int((~some & watch).sum()), int(some.sum()), int((~some & ~watch).sum())


def _days(count: int) -> str:
    return f"{count} day{'' if count == 1 else 's'}"


NO_TRAINING_CHECK = "No training (walks under 60 min aside)"


def _kept_line(label: str, found: tuple[int, int, int, int]) -> str:
    days, kept, broken, unknown = found
    return (
        f"{label}: {_days(days)}; kept on {kept}, not kept on {broken}, can't tell on {unknown} "
        "(no session, and the watch did not record the day)."
    )


def check_lines(part: pd.DataFrame, facts: DayFacts, today: date, climbs: pd.Series) -> list[str]:
    if not facts.has_sessions:
        return [f"Rest days, easy days, hills and the heads-up: {NO_SESSIONS}."]
    lines = [
        _kept_line(NO_TRAINING_CHECK, _kept(part[part["running"] == NO_TRAINING], None)),
        _kept_line("No running", _kept(part[part["running"] == NO_RUNNING], "runs")),
        _kept_line("No strength", _kept(part[part["strength"] == NONE], "strength_sessions")),
    ]
    with_run = part[(part["runs"] > 0).to_numpy()]
    easy = with_run[(with_run["running"] == EASY_ONLY).to_numpy()]
    if facts.names is None:
        lines.append(f"Easy only, with a run: {_days(len(easy))}; {NO_WORKOUT_NAMES}.")
    else:
        swap = easy["swap"].astype(bool)
        hard = ~swap & easy["rpe_hard"].astype(bool)
        under = ~swap & ~hard & easy["rpe_known"].astype(bool)
        unknown = ~swap & ~hard & ~under
        lines.append(
            f"Easy only, with a run: {_days(len(easy))}; a swap to the easy workout on "
            f"{int(swap.sum())}, session RPE 5 or more on {int(hard.sum())}, session RPE under 5 "
            f"on {int(under.sum())}, nothing known on {int(unknown.sum())}."
        )
    hills = with_run[with_run["hill_suggestion"].astype(bool).to_numpy()]
    if facts.names is None:
        lines.append(f"A hill suggestion, with a run: {_days(len(hills))}; {NO_WORKOUT_NAMES}.")
    else:
        lines.append(
            f"A hill suggestion, with a run: {_days(len(hills))}; the hills workout on "
            f"{int(hills['hills_run'].astype(bool).sum())}."
        )
    weeks, reached = 0, 0
    for week, rows in part.groupby(part["date"].map(monday)):
        if week + timedelta(days=6) >= today:
            continue  # the week is not over
        target = _value(rows.sort_values("date")["climb_target_m"].iloc[-1])
        if target is None:
            continue
        weeks += 1
        climbed = float(climbs.get(pd.Timestamp(week), 0.0) or 0.0)
        reached += int(climbed >= target)
    lines.append(f"Climb target reached in {reached} of {weeks} finished weeks with a target.")
    heads = with_run[with_run["heads_up_s"].notna().to_numpy()]
    lines.append(
        f"A heads-up, with a run: {_days(len(heads))}; a run past its limit on "
        f"{int(heads['past_heads_up'].astype(bool).sum())}."
    )
    at_least_one = part["strength"].map(lambda v: v != NONE and int(v) >= 1).to_numpy(dtype=bool)
    rung_rows = (part["rules_version"] >= RUNG_FROM_VERSION).to_numpy(dtype=bool)
    if not rung_rows.any() or (~rung_rows).any():
        lines.append(_failure_line(part[at_least_one & ~rung_rows], facts))
    if rung_rows.any():
        lines.append(_log_line(part[at_least_one & rung_rows], facts))
    return lines


def _failure_line(steps: pd.DataFrame, facts: DayFacts) -> str:
    """Check 8: rules version 2 or earlier, MacroFactor's sets to failure."""
    if facts.mf_dates is None:
        return f"Strength steps (1 or more): {_days(len(steps))}; {NO_MF_EXPORT}."
    logged = steps[steps["mf_workout"].astype(bool).to_numpy()]
    later = int(steps["not_exported"].astype(bool).sum())
    return (
        f"Strength steps (1 or more): {_days(len(steps))}; a set to failure on "
        f"{int(logged['to_failure'].astype(bool).sum())} of the {len(logged)} with a "
        f"MacroFactor workout (export to {day_text(facts.mf_last)}); {later} not yet exported."
    )


def _log_line(rungs: pd.DataFrame, facts: DayFacts) -> str:
    """Check 9 (version 3): rules version 3 or later, the app's own log."""
    if facts.log_sets is None:
        return f"Strength rungs (1 or more): {_days(len(rungs))}; {NO_STRENGTH_LOG}."
    logged = rungs[rungs["log_sets"].astype(bool).to_numpy()]
    return (
        f"Strength rungs (1 or more): {_days(len(rungs))}; of the {len(logged)} with sets in the "
        f"app's log, a set at a letter the rung does not allow on "
        f"{int(logged['log_harder'].astype(bool).sum())}, a set past the day's limit on "
        f"{int(logged['log_past'].astype(bool).sum())}."
    )


# --- new illness or injury answers (section 8), terminal only ---------------------------------


def _flagged(row: dict) -> bool:
    return (
        row.get("illness") in NEW_ILLNESS
        or row.get("injury_running") in LIMITING_INJURY
        or row.get("injury_strength") in LIMITING_INJURY
    )


HIGH_TRIMP_TEXT = (
    "a strength session with high TRIMP (in the top fifth of the 60 days before; sessions without "
    "TRIMP are not judged)"
)


def new_answers_line(
    given: dict[date, dict], rows: pd.DataFrame, first: date, last: date, facts: DayFacts
) -> str:
    """Section 8: the new answers dated first .. last, and how many came within 7 days after a
    run past the heads-up or a high-TRIMP strength session (those days may be before `first`)."""
    past = {d for d, p in zip(rows["date"], rows["past_heads_up"], strict=True) if p}
    new, near_run, near_strength = 0, 0, 0
    for day in sorted(d for d in given if first <= d <= last):
        if not _flagged(given[day]):
            continue
        window = {day - timedelta(days=n) for n in range(1, NEAR_DAYS + 1)}
        before = [d for d in given if d in window]
        if not before or _flagged(given[max(before)]):
            continue
        new += 1
        near_run += bool(window & past)
        near_strength += bool(window & facts.high_trimp_dates)
    if not facts.has_sessions:
        return f"New illness or injury answers: {new}; the sessions before them: {NO_SESSIONS}."
    return (
        f"New illness or injury answers: {new}; {near_run} within 7 days after a run past the "
        f"heads-up; {near_strength} within 7 days after {HIGH_TRIMP_TEXT}."
    )


# --- the report -------------------------------------------------------------------------------


@dataclass(frozen=True)
class StretchResult:
    span: Span
    finished: bool
    stored_on: date | None
    shown: dict  # the figures shown: as stored, or today's
    recomputed: dict | None  # today's, when they differ from the stored figures
    rules_versions: tuple[int, ...]
    notes: tuple[tuple[date, str], ...]
    checks: tuple[str, ...]
    new_answers: str


@dataclass(frozen=True)
class EvalReport:
    version: int
    today: date
    eval_from: date | None
    messages: tuple[str, ...]
    stretches: tuple[StretchResult, ...]
    footer: tuple[str, ...]


def referee_evaluation(
    records: dict[str, OfRecord],
    notes: list[dict],
    tables: Tables,
    today: date,
    store: EvaluationStore | None = None,
    now: str | None = None,
) -> EvalReport:
    """The report as data. With `store`, `EVAL_FROM` and finished stretches are stored the first
    time they are found, and stored ones are shown as stored; `now` is when (ISO, local)."""
    now = now or f"{today.isoformat()}T00:00:00"
    journal = tables.get("journal_morning")
    messages = []
    if journal is None:
        messages.append(NO_CHECK_INS)
    eval_from = store.eval_from() if store is not None else None
    if eval_from is None:
        first = first_answer_date(journal)
        if first is not None:
            eval_from = eval_from_for(first)
            if store is not None:
                store.add_eval_from(eval_from, first, REFEREE_EVAL_NOTE_VERSION, now)
    if eval_from is None:
        messages.append(NO_STRETCH)
        if not records:
            messages.append(NO_CARDS)
        return EvalReport(REFEREE_EVAL_NOTE_VERSION, today, None, tuple(messages), (), FOOTER_LINES)
    if not any(date.fromisoformat(d) >= eval_from for d in records):
        messages.append(NO_CARDS)
    spans = shown_spans(eval_from, today)
    yesterday = today - timedelta(days=1)
    rows = card_rows(records, tables, eval_from, yesterday) if spans else None
    facts = day_facts(tables)
    climbs = views.climb_by_week(tables)
    given = as_given(journal)
    results = []
    for found in spans:
        in_span = (rows["date"] >= found.first) & (rows["date"] <= found.last)
        part = rows[in_span.to_numpy()].reset_index(drop=True)
        finished = found.finished(today)
        current = figures(found.s, part, finished)
        shown, stored_on, recomputed = current, None, None
        if finished and store is not None:
            stored = store.referee_stretch(REFEREE_EVAL_NOTE_VERSION, found.s)
            if stored is None:
                store.add_referee_stretch(
                    REFEREE_EVAL_NOTE_VERSION, found.s, found.first, found.last, current, now
                )
                stored_on = date.fromisoformat(now[:10])
            else:
                shown, stored_on = stored.figures, stored.stored_on
                recomputed = current if current != stored.figures else None
        in_notes = tuple(
            (pd.Timestamp(n["noted_at"]).date(), n["text"])
            for n in notes
            if found.first <= pd.Timestamp(n["noted_at"]).date() <= found.last
        )
        results.append(
            StretchResult(
                found,
                finished,
                stored_on,
                shown,
                recomputed,
                tuple(sorted({int(v) for v in part["rules_version"]})),
                in_notes,
                tuple(check_lines(part, facts, today, climbs)),
                new_answers_line(given, rows, found.first, min(found.last, today), facts),
            )
        )
    return EvalReport(
        REFEREE_EVAL_NOTE_VERSION, today, eval_from, tuple(messages), tuple(results), FOOTER_LINES
    )


# --- as text ----------------------------------------------------------------------------------


def _triple(values) -> str:
    return "/".join(str(v) for v in values)


def count_table(values: dict, labels: dict, indent: str, width: int = 22) -> list[str]:
    """Days by `labels`, against how they felt, one row per label in the note's order."""
    lines = [f"{indent}{'':<{width}}{'too much':>9}{'about right':>13}{'too light':>11}"]
    for key, label in labels.items():
        much, right, light = values[key]
        lines.append(f"{indent}{label:<{width}}{much:>9}{right:>13}{light:>11}")
    return lines


def vs_card_table(by_vs_card: dict, indent: str = "    ") -> list[str]:
    """Count 1 of section 7: training days by "compared with the card", against how they felt."""
    return count_table(by_vs_card, VS_CARD_ROWS, indent)


def _reading_text(found: dict, first: bool) -> str:
    name = "Too much: " if found["r"] == 1 else "Too light:"
    counted, days = found["counted"], found["days"]
    if found["share"] is None:
        return f"  {name} {found['reading']}: {counted} of {days}."
    of = f"{counted} of {days} days done as it said" if first else f"{counted} of {days}"
    return (
        f"  {name} {of}: {found['share']:.1f} % (90 % range {found['low']:.1f} to "
        f"{found['high']:.1f} %): {found['reading']}"
    )


DAY_ROWS = dict(zip(DAY_HELD, DAY_HELD, strict=True))
WIDTH = 100


def _breakdown(values: dict, labels: dict) -> str:
    """In the note's order (stored figures come back from JSON with their keys sorted)."""
    return "; ".join(f"{label} {_triple(values[k])}" for k, label in labels.items())


def _wrapped(line: str) -> list[str]:
    """A long line wrapped at 100 columns, continued 2 further in."""
    if len(line) <= WIDTH:
        return [line]
    indent = " " * (len(line) - len(line.lstrip()))
    return textwrap.wrap(
        line.lstrip(), WIDTH, initial_indent=indent, subsequent_indent=indent + "  "
    )


def strength_rows(versions) -> dict:
    """Count 2's row names for the rules versions of the rows counted (version 3, section 7)."""
    rung = {int(v) >= RUNG_FROM_VERSION for v in versions}
    if rung == {True}:
        return STRENGTH_ROWS_RUNG
    if rung == {True, False}:
        return STRENGTH_ROWS_BOTH
    return STRENGTH_ROWS


def _count_lines(c: dict, indent: str = "  ") -> list[str]:
    """Counts 1-5 of section 7 as text, the readings aside."""
    coverage = c["coverage"]
    deeper = indent + "  "
    return [
        f"{indent}Cards on {coverage['cards']} days, {coverage['check_in']} shown with that day's "
        f"check-in. Next-day answers on the day: {coverage['answered']}; missing or late: "
        f"{coverage['missing']}.",
        f"{indent}Training days, by what you did compared with the card:",
        *vs_card_table(c["vs_card"], deeper),
    ]


def _done_lines(c: dict, versions, indent: str = "  ") -> list[str]:
    deeper = indent + "  "
    strength = _breakdown(c["strength"], strength_rows(versions))
    return [
        f"{indent}Done as it said (too much / about right / too light):",
        f"{deeper}strength, on days with a strength session: {strength}",
        f"{deeper}running, on days with a run: {_breakdown(c['running'], RUNNING_ROWS)}",
        f"{deeper}by what the day held:",
        *count_table(c["day"], DAY_ROWS, deeper + "  ", width=max(map(len, DAY_HELD)) + 2),
    ]


def _figure_lines(shown: dict, versions=()) -> list[str]:
    c = shown["counts"]
    lines = _count_lines(c)
    for i, found in enumerate(shown.get("readings", [])):
        lines.append(_reading_text(found, i == 0))
    lines += _done_lines(c, versions)
    for version, part in sorted(shown.get("by_version", {}).items(), key=lambda x: int(x[0])):
        first, last = date.fromisoformat(part["first"]), date.fromisoformat(part["last"])
        lines.append(
            f"  Rules version {version} alone, {day_text(first)} .. {day_text(last)} (counts "
            "only, no reading):"
        )
        lines += _count_lines(part["counts"], "    ")
        lines += _done_lines(part["counts"], (version,), "    ")
    return lines


def _recomputed_line(current: dict, versions=()) -> list[str]:
    c = current["counts"]
    parts = [
        f"cards {c['coverage']['cards']}, next-day answers {c['coverage']['answered']}",
        "by the card: " + _breakdown(c["vs_card"], VS_CARD_ROWS),
    ]
    for found in current.get("readings", []):
        name = "too much" if found["r"] == 1 else "too light"
        if found["share"] is None:
            parts.append(f"{name} {found['reading']}, {found['counted']} of {found['days']}")
        else:
            parts.append(
                f"{name} {found['counted']} of {found['days']} ({found['share']:.1f} %, "
                f"{found['low']:.1f} to {found['high']:.1f} %): {found['reading']}"
            )
    parts.append("strength " + _breakdown(c["strength"], strength_rows(versions)))
    parts.append("running " + _breakdown(c["running"], RUNNING_ROWS))
    parts.append("by the day " + _breakdown(c["day"], DAY_ROWS))
    text = "recomputed on today's data: " + "; ".join(parts) + "."
    return textwrap.wrap(text, WIDTH, initial_indent="  ", subsequent_indent="    ")


def _stretch_lines(result: StretchResult) -> list[str]:
    span_ = result.span
    dates = f"{day_text(span_.first)} .. {day_text(span_.last)}"
    if result.finished:
        state = "finished"
        if result.stored_on is not None:
            state += f"; stored {day_text(result.stored_on)}"
    else:
        state = f"so far, counts only; finished from {day_text(span_.finishes_on)}"
    versions = ", ".join(str(v) for v in result.rules_versions)
    rules_text = f"Rules version {versions}" if versions else "No cards yet"
    notes = (
        "; ".join(f"settings note {d.day} {d:%b}: {text}" for d, text in result.notes)
        if result.notes
        else "no settings note"
    )
    lines = [f"Stretch {span_.s}, {dates} ({state}).", f"  {rules_text}; {notes}."]
    lines += _figure_lines(result.shown, result.rules_versions)
    if result.recomputed is not None:
        lines += _recomputed_line(result.recomputed, result.rules_versions)
    lines.append("  From data, on today's tables (counts only):")
    lines += [f"    {line}" for line in result.checks]
    lines.append(f"  {result.new_answers}")
    return [part for line in lines for part in _wrapped(line)]


def render_report(report: EvalReport) -> str:
    """The report as text, for `coach referee evaluate`. The fixed texts print whole, one per
    line, on every run."""
    lines = [
        f"Referee evaluation, as of {day_text(report.today)}; note version {report.version}",
        f"Your limits: {LIMITS_TEXT}.",
    ]
    if report.eval_from is not None:
        lines += _wrapped(
            f"Stretches from {day_text(report.eval_from)}: 12 weeks each, from the first full week "
            'whose next-day answers can all include "compared with the card".'
        )
    lines += list(report.messages)
    if report.eval_from is not None and not report.stretches:
        lines.append(f"Stretch 1 starts {day_text(report.eval_from)}.")
    for result in report.stretches:
        lines += ["", *_stretch_lines(result)]
    lines += ["", *report.footer]
    return "\n".join(lines) + "\n"
