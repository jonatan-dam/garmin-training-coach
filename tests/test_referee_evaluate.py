"""M12: the referee's cards against the next-day answers (docs/preregistration/m12.md). Nothing
here is real: every record, check-in and session is made up, and the expected counts are worked
out by hand in the comments.

Acceptance: as given (2), rows (3), readings (4), freezing (5), missing data (8), wording (9).
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from coach.analysis.deviations import FOOTER
from coach.analysis.views import Tables
from coach.evaluate import referee as ev
from coach.evaluate.frozen import EvaluationStore
from coach.recommend.card import make_plan, resolve
from coach.recommend.settings import RefereeSettings
from coach.recommend.store import Card, OfRecord
from tests.test_recovery import CAUSAL
from tests.test_referee_rules import PERSON_STATE, answers, facts_for, planner_facts

NOTE = Path(__file__).resolve().parents[1] / "docs" / "preregistration" / "m12.md"
S = RefereeSettings(race_date=None)
MON = date(2026, 11, 16)  # EVAL_FROM in most tests: the first answer comes on Tue 17 Nov


def day(text: str) -> date:
    return date.fromisoformat(text)


# --- made-up records and tables ---------------------------------------------------------------


def record(on: date, check_in: dict | None = None, number: int = 1, **series) -> OfRecord:
    """A card of record for `on`, made from hand-made facts and resolved with `check_in`."""
    facts = facts_for(on, **series)
    plan = make_plan(facts, S)
    card = Card(number, on.isoformat(), facts["made_at"], plan["rules_version"], S.as_dict(),
                facts, plan)  # fmt: skip
    return OfRecord(card, resolve(plan, check_in), check_in, None)


def records(*found: OfRecord) -> dict[str, OfRecord]:
    return {r.card.card_date: r for r in found}


def entry(
    on: date,
    felt: str | None = None,
    vs: str | None = None,
    submitted: date | None = None,
    version: int = 3,
    illness: str = "none",
    injury_running: str = "none",
    injury_strength: str = "none",
) -> dict:
    """The morning check-in of `on` (answers about the day before), submitted at 06:30."""
    when = pd.Timestamp(submitted or on) + pd.Timedelta(hours=6, minutes=30)
    return {
        "entry_id": f"e-{on}",
        "entry_date": pd.Timestamp(on),
        "submitted_at_utc": (when - pd.Timedelta(hours=1)).tz_localize("UTC"),
        "submitted_local": when,
        "questions_version": version,
        "yesterday_training": felt,
        "yesterday_vs_card": vs,
        "illness": illness,
        "injury_running": injury_running,
        "injury_strength": injury_strength,
    }


def journal(*rows: dict) -> pd.DataFrame:
    frame = pd.DataFrame(list(rows))
    for name in ("yesterday_training", "yesterday_vs_card", "illness", "injury_running",
                 "injury_strength"):  # fmt: skip
        frame[name] = frame[name].astype("string")
    frame["entry_date"] = frame["entry_date"].astype("datetime64[us]")
    return frame


def session(on, group, activity=None, duration=1800.0, distance=5000.0, srpe=None, climb=0.0,
            kind=None, trimp=None):  # fmt: skip
    return {
        "date": pd.Timestamp(on),
        "sport_group": group,
        "activity_type": kind,
        "trimp": trimp,
        "activity_id": activity,
        "duration_s": duration,
        "distance_m": distance,
        "srpe": srpe,
        "elevation_gain_m": climb,
    }


def sessions(*rows: dict) -> pd.DataFrame:
    frame = pd.DataFrame(
        list(rows),
        columns=["date", "sport_group", "activity_type", "activity_id", "duration_s",
                 "distance_m", "srpe", "elevation_gain_m", "trimp"],
    )  # fmt: skip
    frame["date"] = frame["date"].astype("datetime64[us]")
    frame["activity_type"] = frame["activity_type"].astype("string")
    frame["trimp"] = frame["trimp"].astype(float)
    frame["activity_id"] = frame["activity_id"].astype("Int64")
    frame["srpe"] = frame["srpe"].astype("Int64")
    return frame


def observed(*days: date, unobserved: tuple[date, ...] = ()) -> pd.DataFrame:
    rows = [{"date": pd.Timestamp(d), "observed": True} for d in days]
    rows += [{"date": pd.Timestamp(d), "observed": False} for d in unobserved]
    frame = pd.DataFrame(rows)
    frame["date"] = frame["date"].astype("datetime64[us]")
    return frame


def tables(**frames) -> Tables:
    return Tables(frames={k: v for k, v in frames.items() if v is not None})


def evaluate(found, frames: Tables, today: date, store=None, notes=(), now=None):
    return ev.referee_evaluation(found, list(notes), frames, today, store, now)


# --- EVAL_FROM and the stretches (section 5) --------------------------------------------------


@pytest.mark.parametrize(
    "first, expected",
    [
        ("2026-11-16", "2026-11-16"),  # a Monday: X - 1 is Sunday, the next Monday is that day
        ("2026-11-17", "2026-11-16"),  # a Tuesday: Monday 16's card is answered on the 17th
        ("2026-11-18", "2026-11-23"),  # a Wednesday: Monday 16's answer was given on the 17th
        ("2026-11-08", "2026-11-09"),  # a Sunday
    ],
)
def test_eval_from_for_a_first_answer(first, expected):
    assert ev.eval_from_for(day(first)) == day(expected)


def test_x_is_the_earliest_version_3_submission():
    found = journal(
        entry(day("2026-11-14"), "about_right", version=2),
        entry(day("2026-11-18"), "about_right", "as_said"),
        entry(day("2026-11-17"), "about_right", "as_said", submitted=day("2026-11-19")),
    )
    assert ev.first_answer_date(found) == day("2026-11-18")
    assert ev.first_answer_date(journal(entry(day("2026-11-14"), version=2))) is None
    assert ev.first_answer_date(None) is None


def test_stretches_fall_on_fixed_dates_and_finish_on_the_tuesday_after():
    one, two = ev.span(MON, 1), ev.span(MON, 2)
    assert (one.first, one.last) == (day("2026-11-16"), day("2027-02-07"))
    assert (two.first, two.last) == (day("2027-02-08"), day("2027-05-02"))
    assert not one.finished(day("2027-02-08")) and one.finished(day("2027-02-09"))
    assert ev.shown_spans(MON, day("2026-11-16")) == []  # yesterday is before the first week
    assert [s.s for s in ev.shown_spans(MON, day("2026-11-17"))] == [1]
    assert [s.s for s in ev.shown_spans(MON, day("2027-02-08"))] == [1]  # yesterday: Sun 7 Feb
    assert [s.s for s in ev.shown_spans(MON, day("2027-02-09"))] == [1, 2]


# --- as given, and the rows (sections 1 and 3) ------------------------------------------------


def small_week():
    """Cards Mon 16 .. Fri 20 Nov (none on Sat 21); next-day answers:
    16: too much, as it said (given on the 17th)  -> a training day done as the card said
    17: no training, as it said                     -> not a training day
    18: about right, didn't see the card            -> a training day, not done as it said
    19: entered on the 21st for the 20th            -> late: missing or late
    20: no entry on the 21st                        -> missing
    21: an answer on the 22nd, but no card          -> no row
    """
    found = records(
        record(MON, answers(fatigue=4, stress=5)),  # easy only, 2 steps, shown with check-in
        record(day("2026-11-17")),
        record(day("2026-11-18")),
        record(day("2026-11-19")),
        record(day("2026-11-20")),
    )
    check_ins = journal(
        entry(day("2026-11-17"), "too_much", "as_said"),
        entry(day("2026-11-18"), "no_training", "as_said"),
        entry(day("2026-11-19"), "about_right", "not_seen"),
        entry(day("2026-11-20"), "too_light", "as_said", submitted=day("2026-11-21")),
        entry(day("2026-11-22"), "too_much", "more"),
    )
    load = sessions(
        session(MON, "run", 1, srpe=6),
        session(MON, "strength", 2),
        session(day("2026-11-18"), "strength", 3),
        session(day("2026-11-19"), "walk_hike", 4, kind="hiking"),
    )
    days = observed(MON, day("2026-11-17"), day("2026-11-18"), day("2026-11-19"),
                    unobserved=(day("2026-11-20"),))  # fmt: skip
    return found, tables(journal_morning=check_ins, session_load=load, daily_load=days)


def test_an_answer_entered_on_a_later_day_is_never_used():
    _found, frames = small_week()
    answers_by_card = ev.next_day_answers(frames.get("journal_morning"))
    assert answers_by_card[MON] == ev.NextDay("too_much", "as_said")
    assert day("2026-11-19") not in answers_by_card  # its entry came on the 21st
    assert answers_by_card[day("2026-11-21")] == ev.NextDay("too_much", "more")


def test_rows_by_hand():
    found, frames = small_week()
    rows = ev.card_rows(found, frames, MON, day("2026-11-22"))
    assert list(rows["date"]) == [MON + timedelta(days=n) for n in range(5)]  # no row on the 21st
    first = rows.iloc[0]
    assert (first["running"], first["strength"], first["check_in"]) == (ev.EASY_ONLY, 2, True)
    assert (first["felt"], first["vs_card"], first["day_held"]) == (
        "too_much",
        "as_said",
        ev.RUN_AND_STRENGTH,
    )
    assert list(rows["running"][1:]) == [ev.AS_IS] * 4  # no check-in: as is
    assert list(rows["day_held"]) == [
        ev.RUN_AND_STRENGTH,
        ev.NOTHING,
        ev.STRENGTH_ONLY,
        ev.OTHER_ONLY,
        ev.NOTHING,
    ]
    assert list(rows["answered"]) == [True, True, True, False, False]
    assert list(rows["watch_day"]) == [True, True, True, True, False]


def test_counts_by_hand():
    found, frames = small_week()
    rows = ev.card_rows(found, frames, MON, day("2026-11-22"))
    counted = ev.counts(rows)
    assert counted["coverage"] == {"cards": 5, "check_in": 1, "answered": 3, "missing": 2}
    # Training days: the 16th (too much, as it said) and the 18th (about right, didn't see).
    assert counted["vs_card"] == {
        "as_said": [1, 0, 0],
        "more": [0, 0, 0],
        "less": [0, 0, 0],
        "not_seen": [0, 1, 0],
        "no_answer": [0, 0, 0],
    }
    # Done as it said: only the 16th (2 steps with a strength session; easy only with a run).
    assert counted["strength"] == {"0": [0, 0, 0], "1": [0, 0, 0], "2+": [1, 0, 0],
                                   "none": [0, 0, 0]}  # fmt: skip
    assert counted["running"] == {"as is": [0, 0, 0], "easy only": [1, 0, 0], "off": [0, 0, 0]}
    assert counted["day"][ev.RUN_AND_STRENGTH] == [1, 0, 0]
    assert sum(sum(v) for v in counted["day"].values()) == 1


def test_a_version_2_answer_counts_as_no_answer_compared_with_the_card():
    found = records(record(MON))
    frames = tables(journal_morning=journal(entry(day("2026-11-17"), "about_right", version=2)))
    counted = ev.counts(ev.card_rows(found, frames, MON, MON))
    assert counted["vs_card"]["no_answer"] == [0, 1, 0]


# --- readings (section 6) ---------------------------------------------------------------------


def _done(weeks: list[list[str]]) -> pd.DataFrame:
    """Days done as the card said: one list of `felt` codes per week, from Mon 16 Nov."""
    rows = []
    for w, felt in enumerate(weeks):
        for n, code in enumerate(felt):
            rows.append({"date": MON + timedelta(weeks=w, days=n % 7), "felt": code})
    return pd.DataFrame(rows)


def _by_hand(seed: int, weeks: list[list[str]], code: str) -> tuple[float, float]:
    """The note's resampling written out: draw m week indices, add up the drawn weeks."""
    counted = np.array([sum(f == code for f in week) for week in weeks], dtype=float)
    days = np.array([len(week) for week in weeks], dtype=float)
    rng = np.random.default_rng(seed)
    shares = []
    for _ in range(2000):
        index = rng.integers(0, len(weeks), size=len(weeks))
        shares.append(counted[index].sum() / days[index].sum())
    low, high = np.percentile(shares, (5, 95))
    return ev.round_half_away(100 * low, 1), ev.round_half_away(100 * high, 1)


def test_reading_share_and_range_by_hand_with_the_notes_seeds():
    # 12 weeks of 5 days: too much on the Monday of weeks 1-6 (6 of 60 = 10.0 %), too light on
    # the Tuesday of weeks 1-9 (9 of 60 = 15.0 %).
    weeks = []
    for w in range(12):
        week = ["about_right"] * 5
        if w < 6:
            week[0] = "too_much"
        if w < 9:
            week[1] = "too_light"
        weeks.append(week)
    done = _done(weeks)
    much = ev.reading(1, ev.LIMITS[0], done)
    light = ev.reading(1, ev.LIMITS[1], done)
    assert (much["counted"], much["days"], much["share"]) == (6, 60, 10.0)
    assert (light["counted"], light["days"], light["share"]) == (9, 60, 15.0)
    assert (much["low"], much["high"]) == _by_hand(20261107 + 10 + 1, weeks, "too_much")
    assert (light["low"], light["high"]) == _by_hand(20261107 + 10 + 2, weeks, "too_light")
    assert much["low"] < 10.0 and much["reading"] == ev.NOT_CLEARLY
    # Stretch 2 draws from its own seed, 20261107 + 20 + r.
    second = ev.reading(2, ev.LIMITS[0], done)
    assert (second["low"], second["high"]) == _by_hand(20261107 + 20 + 1, weeks, "too_much")


def test_29_days_read_too_few_and_30_a_reading():
    few = ev.reading(1, ev.LIMITS[0], _done([["too_much"] + ["about_right"] * 4] * 5 +
                                           [["about_right"] * 4]))  # fmt: skip
    assert few["days"] == 29 and few["reading"] == "too few (29 days)" and few["share"] is None
    enough = ev.reading(1, ev.LIMITS[0], _done([["too_much"] + ["about_right"] * 4] * 6))
    assert enough["days"] == 30 and enough["share"] == 20.0
    assert enough["reading"] in (ev.MORE_OFTEN, ev.NOT_CLEARLY)


def test_a_range_whose_low_end_equals_the_limit_is_not_above_it():
    # Every week exactly 1 in 10 too much: every resample is 10.0 %, so the low end is 10.0 %.
    at_limit = ev.reading(1, ev.LIMITS[0], _done([["too_much"] + ["about_right"] * 9] * 3))
    assert (at_limit["share"], at_limit["low"], at_limit["high"]) == (10.0, 10.0, 10.0)
    assert at_limit["reading"] == ev.NOT_CLEARLY
    # 101 in 1,000 each week: 10.1 % throughout, just above.
    week = ["too_much"] * 101 + ["about_right"] * 899
    above = ev.reading(1, ev.LIMITS[0], _done([week] * 3))
    assert (above["low"], above["reading"]) == (10.1, ev.MORE_OFTEN)
    # Too light against its own limit of 1 in 5.
    light = ev.reading(1, ev.LIMITS[1], _done([["too_light"] * 2 + ["about_right"] * 8] * 3))
    assert (light["low"], light["reading"]) == (20.0, ev.NOT_CLEARLY)


def test_the_replay_direction_by_hand():
    as_is = resolve(make_plan(facts_for(MON), S), answers())
    easy = resolve(make_plan(facts_for(MON), S), answers(fatigue=4, stress=5))  # easy, 2 steps
    one = resolve(make_plan(facts_for(MON), S), answers(fatigue=4))  # as is, 1 step
    none = resolve(make_plan(facts_for(MON), S), answers(injury_strength="prevents"))
    assert ev.direction(as_is, easy, 2) == "lighter" and ev.direction(easy, as_is, 2) == "heavier"
    assert ev.direction(as_is, none, 2) == "lighter" and ev.direction(one, as_is, 2) == "heavier"
    assert ev.direction(one, none, 2) == "lighter"  # none is lighter than any number of steps
    mixed = resolve(make_plan(facts_for(MON), S), answers(illness="above_neck"))  # easy, 1 step
    assert ev.direction(easy, mixed, 2) == "heavier"  # running the same class, strength 2 -> 1
    assert ev.direction(none, easy, 2) == "mixed"  # running lighter, strength heavier
    assert ev.direction(as_is, as_is, 2) == "other lines only"


# --- the checks from data (section 4) ---------------------------------------------------------


def checks_week():
    """A made-up week, Mon 16 .. Sun 22 Nov, and Mon 23 Nov; today is Tue 24 Nov.
    16 no training: a 20-minute walk, a watch day   -> kept (a short walk is no session)
    17 no training: a 70-minute walk                 -> not kept
    18 no training: no session, not a watch day      -> can't tell
    19 no running: strength only                     -> kept
    20 easy only (injury limits running): a run done with "Easy (HR cap)" -> a swap
    21 easy only, 1 step (illness above the neck): a run at session RPE 6; a MacroFactor
       workout with a set at 0 reps in reserve      -> RPE 5 or more; a set to failure
    22 as is, hills suggested, heads-up 3,300 s / 11 km: a 3,400 s run with "Hills (HR cap)"
    23 as is, 1 step (fatigue 4): after the export's last day (21st) -> not yet exported
    Climb on foot in the week: 30 + 20 + 10 + 50 = 110 m against the target of 100 m.
    """
    fever = answers(illness="below_neck_or_fever")
    found = records(
        record(MON, fever),
        record(day("2026-11-17"), fever),
        record(day("2026-11-18"), fever),
        record(day("2026-11-19"), answers(injury_running="prevents")),
        record(day("2026-11-20"), answers(injury_running="limits")),
        record(day("2026-11-21"), answers(illness="above_neck")),
        record(day("2026-11-22"), None, longest_s={5: 3000.0}, longest_m={5: 10000.0}),
        record(day("2026-11-23"), answers(fatigue=4)),
    )
    load = sessions(
        session(MON, "walk_hike", 9, duration=1200.0, kind="walking"),
        session(
            day("2026-11-17"), "walk_hike", 10, duration=4200.0, climb=30.0, kind="walking"
        ),  # fmt: skip
        session(day("2026-11-19"), "strength", 11),
        session(day("2026-11-20"), "run", 12, climb=20.0),
        session(day("2026-11-21"), "run", 13, srpe=6, climb=10.0),
        session(day("2026-11-22"), "run", 14, duration=3400.0, distance=9000.0, climb=50.0),
    )
    workouts = pd.DataFrame(
        {"activity_id": [12, 14], "workout_name": [" easy (HR cap)", "Hills (HR cap)"]}
    )
    mf = pd.DataFrame({"date": pd.to_datetime(["2026-11-19", "2026-11-21"])})
    sets = pd.DataFrame(
        {
            "date": pd.to_datetime(["2026-11-19", "2026-11-21", "2026-11-21"]),
            "set_type": ["warm_up", "standard", "standard"],
            "rir": [0.0, 2.0, 0.0],
        }
    )
    days = observed(*(MON + timedelta(days=n) for n in (0, 1, 3, 4, 5, 6, 7)),
                    unobserved=(day("2026-11-18"),))  # fmt: skip
    check_ins = journal(
        entry(day("2026-11-15")),  # version 3 from the 15th: EVAL_FROM Mon 16 Nov
        entry(day("2026-11-16"), illness="below_neck_or_fever"),  # new (the 15th had none)
        entry(day("2026-11-17"), illness="below_neck_or_fever"),  # not new
        entry(day("2026-11-18")),
        entry(day("2026-11-19"), injury_running="prevents"),  # new
        entry(day("2026-11-20"), injury_running="limits"),  # not new
        entry(day("2026-11-21"), illness="above_neck"),  # not new
        entry(day("2026-11-22")),
        entry(day("2026-11-23"), injury_strength="limits"),  # new, after the run past the limit
    )
    frames = tables(
        journal_morning=check_ins,
        session_load=load,
        daily_load=days,
        activity_workouts=workouts,
        mf_workouts=mf,
        mf_sets=sets,
    )
    return found, frames


def test_checks_by_hand():
    found, frames = checks_week()
    report = evaluate(found, frames, day("2026-11-24"))
    (stretch,) = report.stretches
    lines = stretch.checks
    tail = "(no session, and the watch did not record the day)."
    assert lines[0] == (
        f"No training (walks under 60 min aside): 3 days; kept on 1, not kept on 1, can't tell "
        f"on 1 {tail}"
    )
    assert lines[1] == f"No running: 1 day; kept on 1, not kept on 0, can't tell on 0 {tail}"
    # No strength: the three fever days; the 17th's walk is no strength session.
    assert lines[2] == f"No strength: 3 days; kept on 2, not kept on 0, can't tell on 1 {tail}"
    assert lines[3] == (
        "Easy only, with a run: 2 days; a swap to the easy workout on 1, session RPE 5 or more "
        "on 1, session RPE under 5 on 0, nothing known on 0."
    )
    assert lines[4] == "A hill suggestion, with a run: 1 day; the hills workout on 1."
    assert lines[5] == "Climb target reached in 1 of 1 finished weeks with a target."
    assert lines[6] == "A heads-up, with a run: 1 day; a run past its limit on 1."
    assert lines[7] == (
        "Strength steps (1 or more): 2 days; a set to failure on 1 of the 1 with a MacroFactor "
        "workout (export to Sat 21 Nov 2026); 1 not yet exported."
    )
    assert stretch.new_answers == (
        "New illness or injury answers: 3; 1 within 7 days after a run past the heads-up; "
        f"0 within 7 days after {ev.HIGH_TRIMP_TEXT}."
    )


def test_checks_say_what_they_could_not_see():
    found, frames = checks_week()
    fewer = Tables(
        frames={k: v for k, v in frames.frames.items() if k not in ("activity_workouts",
                                                                     "mf_workouts")}
    )  # fmt: skip
    lines = evaluate(found, fewer, day("2026-11-24")).stretches[0].checks
    assert lines[3] == f"Easy only, with a run: 2 days; {ev.NO_WORKOUT_NAMES}."
    assert lines[4] == f"A hill suggestion, with a run: 1 day; {ev.NO_WORKOUT_NAMES}."
    assert lines[7] == f"Strength steps (1 or more): 2 days; {ev.NO_MF_EXPORT}."
    no_sessions = Tables(frames={k: v for k, v in frames.frames.items() if k != "session_load"})
    (stretch,) = evaluate(found, no_sessions, day("2026-11-24")).stretches
    assert ev.NO_SESSIONS in stretch.checks[0]
    assert stretch.new_answers == (
        f"New illness or injury answers: 3; the sessions before them: {ev.NO_SESSIONS}."
    )


# --- version 2: short walks, the eight groups, high-TRIMP strength (sections 1, 3, 8) ---------


def test_what_the_day_held_in_eight_groups():
    expected = {
        (1, 1, 1): ev.RUN_STRENGTH_AND_OTHER,
        (1, 1, 0): ev.RUN_AND_STRENGTH,
        (2, 0, 1): ev.RUN_AND_OTHER,
        (0, 1, 3): ev.STRENGTH_AND_OTHER,
        (1, 0, 0): ev.RUN_ONLY,
        (0, 2, 0): ev.STRENGTH_ONLY,
        (0, 0, 1): ev.OTHER_ONLY,
        (0, 0, 0): ev.NOTHING,
    }
    for kinds, held in expected.items():
        assert ev._day_held(*kinds) == held
    assert sorted(expected.values()) == sorted(ev.DAY_HELD)


def test_short_walks_count_as_no_session():
    """Mon 16 .. Fri 20 Nov:
    16 a run and a 59-minute 59-second walk   -> run only (the walk is short)
    17 strength and a 60-minute walk          -> strength and other (60 minutes is not short)
    18 a 20-minute hike                       -> other only (a hike is never a short walk)
    19 a run, strength and bouldering         -> run, strength and other
    20 two short walks                        -> nothing recorded or short walks only
    """
    found = records(*(record(MON + timedelta(days=n)) for n in range(5)))
    load = sessions(
        session(MON, "run", 1),
        session(MON, "walk_hike", 2, duration=3599.0, kind="walking"),
        session(day("2026-11-17"), "strength", 3),
        session(day("2026-11-17"), "walk_hike", 4, duration=3600.0, kind="walking"),
        session(day("2026-11-18"), "walk_hike", 5, duration=1200.0, kind="hiking"),
        session(day("2026-11-19"), "run", 6),
        session(day("2026-11-19"), "strength", 7),
        session(day("2026-11-19"), "climb", 8, kind="bouldering"),
        session(day("2026-11-20"), "walk_hike", 9, duration=900.0, kind="walking"),
        session(day("2026-11-20"), "walk_hike", 10, duration=1500.0, kind="walking"),
    )
    days = observed(*(MON + timedelta(days=n) for n in range(5)))
    frames = tables(journal_morning=journal(entry(MON)), session_load=load, daily_load=days)
    rows = ev.card_rows(found, frames, MON, day("2026-11-20"))
    assert list(rows["day_held"]) == [
        ev.RUN_ONLY,
        ev.STRENGTH_AND_OTHER,
        ev.OTHER_ONLY,
        ev.RUN_STRENGTH_AND_OTHER,
        ev.NOTHING,
    ]
    assert list(rows["other_sessions"]) == [0, 1, 1, 1, 0]


def strength_history(*extra: dict) -> pd.DataFrame:
    """Ten strength sessions with TRIMP 10, 20, .. 100 on Thu 1 .. Sat 10 Oct, plus `extra`.
    Their 80th percentile is 82: position 0.8 x 9 = 7.2, so 80 + 0.2 x (90 - 80)."""
    base = [session(date(2026, 10, n), "strength", 100 + n, trimp=10.0 * n) for n in range(1, 11)]
    return sessions(*base, *extra)


def test_a_strength_session_with_high_trimp_by_hand():
    assert np.percentile([10.0 * n for n in range(1, 11)], 80) == 82.0
    nov30, dec1 = day("2026-11-30"), day("2026-12-01")  # 1 Oct is 60 days before Mon 30 Nov

    def strong(*extra: dict) -> set[date]:
        return ev.high_trimp_dates(strength_history(*extra))

    assert strong() == set()  # none of the ten has 10 others before it
    assert strong(session(nov30, "strength", 1, trimp=83.0)) == {nov30}
    assert strong(session(nov30, "strength", 1, trimp=82.0)) == set()  # not above
    assert strong(session(dec1, "strength", 1, trimp=500.0)) == set()  # 9 in the 60 days
    assert strong(session(nov30, "strength", 1, trimp=None)) == set()  # not judged
    assert strong(session(nov30, "run", 1, trimp=500.0)) == set()  # not a strength session
    # A session without TRIMP is left out of the 60 days, so only 9 are left.
    history = strength_history(session(nov30, "strength", 1, trimp=83.0))
    history.loc[0, "trimp"] = np.nan
    assert ev.high_trimp_dates(history) == set()
    # Another session the same day is not "before" it.
    same_day = [session(nov30, "strength", 2, trimp=1.0)] * 5
    assert strong(*same_day, session(nov30, "strength", 1, trimp=83.0)) == {nov30}


def test_new_answers_near_a_high_trimp_strength_session():
    """Check-ins every day 22 Nov .. 10 Dec; a strength session with TRIMP 83 on Mon 30 Nov (high,
    as above, and before the stretch's first day here, 1 Dec); a run past the heads-up on 8 Dec.
    7 Dec: an injury that limits strength, after a clean 6 Dec -> new; 30 Nov is E-7: near
    9 Dec: illness above the neck, after a clean 8 Dec       -> new; 8 Dec's run is E-1: near
    """
    clean = [entry(day("2026-11-22") + timedelta(days=n)) for n in range(19)]
    flagged = {
        day("2026-12-07"): entry(day("2026-12-07"), injury_strength="limits"),
        day("2026-12-09"): entry(day("2026-12-09"), illness="above_neck"),
    }
    rows_in = [flagged.get(r["entry_date"].date(), r) for r in clean]
    given = ev.as_given(journal(*rows_in))
    load = strength_history(session(day("2026-11-30"), "strength", 1, trimp=83.0))
    facts = ev.day_facts(tables(session_load=load))
    past = pd.DataFrame({"date": [day("2026-12-08")], "past_heads_up": [True]})
    line = ev.new_answers_line(given, past, day("2026-12-01"), day("2026-12-10"), facts)
    assert line == (
        "New illness or injury answers: 2; 1 within 7 days after a run past the heads-up; "
        f"1 within 7 days after {ev.HIGH_TRIMP_TEXT}."
    )
    # From 8 Dec only the 9th's answer is in the stretch; the session on 30 Nov is too far back.
    line = ev.new_answers_line(given, past, day("2026-12-08"), day("2026-12-10"), facts)
    assert line.startswith("New illness or injury answers: 1; 1 within 7 days after a run past")
    assert line.endswith(f"; 0 within 7 days after {ev.HIGH_TRIMP_TEXT}.")


# --- a whole stretch, the readings and freezing (sections 6, 10) ------------------------------


def full_stretch(late: bool = False):
    """Cards every day of stretch 1 (16 Nov 2026 .. 7 Feb 2027), as is with nothing past a
    cut-off, each answered the next morning. Weeks 1-12: Monday to Friday done as it said, too
    much on the Monday of weeks 1-4 (4 of 60), too light on the Tuesday of weeks 1-10 (10 of
    60); Saturday about right, more than it said; Sunday no training. A strength session on
    Mondays, Wednesdays and Fridays only."""
    found, rows = {}, []
    for n in range(84):
        on = MON + timedelta(days=n)
        found |= records(record(on, answers(), number=n + 1))
        w, weekday = divmod(n, 7)
        felt, vs = "about_right", "as_said"
        if weekday == 0 and w < 4:
            felt = "too_much"
        if weekday == 1 and w < 10:
            felt = "too_light"
        if weekday == 5:
            vs = "more"
        if weekday == 6:
            felt = "no_training"
        rows.append(entry(on + timedelta(days=1), felt, vs))
    strength_days = [n for n in range(84) if n % 7 in (0, 2, 4)]  # Mondays, Wednesdays, Fridays
    load = [session(MON + timedelta(days=n), "strength", 100 + n) for n in strength_days]
    frames = tables(journal_morning=journal(*rows), session_load=sessions(*load),
                    daily_load=observed(*(MON + timedelta(days=n) for n in range(84))))  # fmt: skip
    return found, frames


FINISHED_DAY = day("2027-02-09")


def test_a_finished_stretch_reads_against_the_limits():
    found, frames = full_stretch()
    report = evaluate(found, frames, FINISHED_DAY)
    one, two = report.stretches
    assert one.finished and not two.finished and "readings" not in two.shown
    much, light = one.shown["readings"]
    assert (much["counted"], much["days"], much["share"]) == (4, 60, 6.7)
    assert (light["counted"], light["days"], light["share"]) == (10, 60, 16.7)
    assert much["reading"] == light["reading"] == ev.NOT_CLEARLY
    counted = one.shown["counts"]
    assert counted["coverage"] == {"cards": 84, "check_in": 84, "answered": 84, "missing": 0}
    assert counted["vs_card"]["as_said"] == [4, 46, 10]
    assert counted["vs_card"]["more"] == [0, 12, 0]
    # Done with a strength session: Mon, Wed, Fri of 12 weeks, 36 days; too much on 4 Mondays.
    assert counted["strength"]["0"] == [4, 32, 0]
    assert counted["day"][ev.STRENGTH_ONLY] == [4, 32, 0]
    assert counted["day"][ev.NOTHING] == [0, 14, 10]  # Tuesdays and Thursdays
    assert two.shown["counts"]["coverage"]["cards"] == 0  # no card for Mon 8 Feb
    text = ev.render_report(report)
    assert "Stretch 1, Mon 16 Nov 2026 .. Sun 7 Feb 2027 (finished)" in text
    assert "Too much:  4 of 60 days done as it said: 6.7 % (90 % range" in text
    assert "Stretch 2, Mon 8 Feb 2027 .. Sun 2 May 2027 (so far, counts only; finished from " \
           "Tue 4 May 2027)" in text  # fmt: skip


def test_an_unfinished_stretch_shows_counts_only():
    found, frames = full_stretch()
    report = evaluate(found, frames, day("2027-02-08"))  # Monday: the 7th's answer may still come
    (one,) = report.stretches
    assert not one.finished and "readings" not in one.shown
    assert "Too much" not in ev.render_report(report)


def test_a_rerun_gives_byte_identical_output(tmp_path):
    found, frames = full_stretch()
    first = ev.render_report(evaluate(found, frames, FINISHED_DAY))
    assert ev.render_report(evaluate(found, frames, FINISHED_DAY)).encode() == first.encode()
    with EvaluationStore(tmp_path / "e.sqlite") as store:
        stored = ev.render_report(evaluate(found, frames, FINISHED_DAY, store))
        again = ev.render_report(evaluate(found, frames, FINISHED_DAY, store))
    assert stored == again
    assert stored.replace("finished; stored Tue 9 Feb 2027", "finished") == first


def test_a_finished_stretch_is_stored_once_then_shown_the_same(tmp_path):
    found, frames = full_stretch()
    with EvaluationStore(tmp_path / "e.sqlite") as store:
        first = evaluate(found, frames, FINISHED_DAY, store, now="2027-02-09T08:00:00+01:00")
        assert store.eval_from() == MON
        assert store.counts() == {"eval_from": 1, "referee_stretches": 1, "model_stretches": 0}
        later = evaluate(found, frames, day("2027-03-01"), store, now="2027-03-01T08:00:00+01:00")
        assert store.counts()["referee_stretches"] == 1  # stretch 2 is not finished yet
    assert first.stretches[0].stored_on == later.stretches[0].stored_on == FINISHED_DAY
    assert later.stretches[0].shown == first.stretches[0].shown
    assert later.stretches[0].recomputed is None


def _with(frames: Tables, **changes) -> Tables:
    return Tables(frames={**frames.frames, **changes})


@pytest.mark.parametrize("change", ["late_check_in", "export", "late_activity"])
def test_later_data_leave_a_stored_stretch_unchanged_and_show_recomputed(tmp_path, change):
    found, frames = full_stretch()
    with EvaluationStore(tmp_path / "e.sqlite") as store:
        first = evaluate(found, frames, FINISHED_DAY, store)
        check_ins, load = frames.get("journal_morning"), frames.get("session_load")
        if change == "late_check_in":
            # Tue 17 Nov's check-in (about Mon 16, too much) entered again on 10 Feb: not as
            # given any more, so the 16th drops out of today's figures.
            rows = check_ins[check_ins["entry_date"] != pd.Timestamp("2026-11-17")]
            late = journal(entry(day("2026-11-17"), "too_much", "as_said",
                                 submitted=day("2027-02-10")))  # fmt: skip
            changed = _with(frames, journal_morning=pd.concat([rows, late], ignore_index=True))
        elif change == "export":
            # A MacroFactor export adds a workout on a Tuesday with no Garmin activity (C5).
            extra = sessions(session(day("2026-11-17"), "strength", None))
            changed = _with(frames, session_load=pd.concat([load, extra], ignore_index=True))
        else:
            extra = sessions(session(day("2026-11-17"), "run", 999))
            changed = _with(frames, session_load=pd.concat([load, extra], ignore_index=True))
        later = evaluate(found, changed, day("2027-02-11"), store)
    stored, recomputed = later.stretches[0].shown, later.stretches[0].recomputed
    assert stored == first.stretches[0].shown
    assert recomputed is not None and recomputed != stored
    text = ev.render_report(later)
    assert "  recomputed on today's data: " in text
    assert "finished; stored Tue 9 Feb 2027" in text


def test_the_stored_eval_from_does_not_move(tmp_path):
    found, frames = full_stretch()
    with EvaluationStore(tmp_path / "e.sqlite") as store:
        evaluate(found, frames, day("2026-11-20"), store)
        check_ins = frames.get("journal_morning")
        # The first version 3 entry is replaced by a later submission: X would now be the 18th.
        rows = check_ins[check_ins["entry_date"] != pd.Timestamp("2026-11-17")]
        late = journal(entry(day("2026-11-17"), "too_much", "as_said", submitted=day("2026-11-20")))
        moved = _with(frames, journal_morning=pd.concat([rows, late], ignore_index=True))
        assert ev.eval_from_for(ev.first_answer_date(moved.get("journal_morning"))) == day(
            "2026-11-23"
        )
        assert evaluate(found, moved, day("2026-11-25"), store).eval_from == MON


# --- missing data (acceptance 8) --------------------------------------------------------------


def test_no_record_no_check_ins_no_version_3():
    _found, frames = full_stretch()
    no_record = evaluate({}, frames, FINISHED_DAY)
    assert ev.NO_CARDS in no_record.messages
    nothing = evaluate({}, Tables(), FINISHED_DAY)
    assert nothing.messages == (ev.NO_CHECK_INS, ev.NO_STRETCH, ev.NO_CARDS)
    version_2 = tables(journal_morning=journal(entry(MON, "about_right", version=2)))
    report = evaluate(records(record(MON)), version_2, FINISHED_DAY)
    assert report.messages == (ev.NO_STRETCH,) and report.stretches == ()
    for found in (no_record, nothing, report):
        text = ev.render_report(found)
        for line in ev.FOOTER_LINES:
            assert line in text


def test_before_the_first_week_it_says_when_stretch_1_starts():
    _found, frames = full_stretch()
    report = evaluate({}, frames, MON)
    assert report.eval_from == MON and report.stretches == ()
    assert "Stretch 1 starts Mon 16 Nov 2026." in ev.render_report(report)


# --- wording (acceptance 9) and the note's texts ----------------------------------------------


def _section(note: str, number: int) -> str:
    return note.split(f"\n## {number}. ", 1)[1].split("\n## ", 1)[0]


def test_the_fixed_texts_are_the_notes_word_for_word():
    note = NOTE.read_text(encoding="utf-8")
    footer = re.findall(r'^\d\. "(.+)"$', _section(note, 11), flags=re.MULTILINE)
    assert tuple(footer) == ev.FOOTER_LINES[:6]
    assert ev.FOOTER_LINES[6] == FOOTER
    for text in (ev.NO_CARDS, ev.NO_STRETCH, ev.NO_CHECK_INS, ev.NO_WORKOUT_NAMES,
                 ev.NO_MF_EXPORT, ev.NO_STRENGTH_LOG, ev.MORE_OFTEN, ev.NOT_CLEARLY,
                 ev.REPLAY_LAST):  # fmt: skip
        assert f'"{text}' in note, text
    assert '"too few ({n} days)"' in note
    assert ev.LIMITS_TEXT in note and "note version {REFEREE_EVAL_NOTE_VERSION}" in note
    assert ev.REFEREE_EVAL_NOTE_VERSION == 3
    assert "`REFEREE_EVAL_NOTE_VERSION = 3`" in note and "- **Version 3, 2026-12-04:**" in note
    # Count 2's row names (section 7), as the note gives them.
    for rows in (ev.STRENGTH_ROWS, ev.STRENGTH_ROWS_RUNG, ev.STRENGTH_ROWS_BOTH):
        for name in list(rows.values())[:3]:
            assert f"*{name}*" in _section(note, 7), name


def test_every_text_passes_the_causal_wording_check():
    found, frames = full_stretch()
    states = [
        evaluate(found, frames, FINISHED_DAY),
        evaluate(found, frames, day("2026-12-01")),
        evaluate({}, Tables(), FINISHED_DAY),
        evaluate(*checks_week(), day("2026-11-24")),
    ]
    for report in states:
        text = ev.render_report(report)
        assert CAUSAL.search(text.replace(FOOTER, "")) is None, CAUSAL.search(text)
        assert PERSON_STATE.search(text.replace(FOOTER, "")) is None
        assert text.splitlines()[0].endswith("note version 3")
        assert "Your limits: too much 1 in 10, too light 1 in 5." in text


# --- version 3: the strength planner's switch (sections 1, 4, 7; D106) ------------------------


def record_v3(on: date, rung: int | None, check_in: dict | None = None, number: int = 1):
    """A card of rules version 3 for `on`, made up by hand: as `record`, with the planner's rung
    in its resolved strength line (None: no strength). The steps are left as M9 counts them, so a
    test can tell the two apart."""
    found = record(on, check_in, number)
    resolved = json_copy(found.resolved)
    if rung is None:
        resolved["strength"] |= {"none": True, "steps": None, "rung": None}
    else:
        resolved["strength"] |= {"none": False, "rung": rung}
    card = Card(found.card.id, found.card.card_date, found.card.made_at, 3, found.card.settings,
                found.card.facts, found.card.plan | {"rules_version": 3})  # fmt: skip
    return OfRecord(card, resolved, check_in, None)


def json_copy(value):
    import json

    return json.loads(json.dumps(value))


def log_rows(*rows: tuple) -> pd.DataFrame:
    """`strength_log` rows: (date, kind, letter, counted)."""
    frame = pd.DataFrame(
        [{"date": pd.Timestamp(d), "kind": k, "letter": letter, "counted": c}
         for d, k, letter, c in rows],
        columns=["date", "kind", "letter", "counted"],
    )  # fmt: skip
    frame["date"] = frame["date"].astype("datetime64[us]")
    frame["counted"] = frame["counted"].astype("boolean")
    return frame


def test_the_strength_line_is_the_steps_to_version_2_and_the_rung_from_version_3():
    as_is = record(MON, answers(fatigue=4))  # version 2: 1 step
    assert ev.strength_line(as_is.resolved, as_is.card.rules_version) == 1
    rung = record_v3(MON, 3, answers(fatigue=4))  # the same card's steps are 1; its rung is 3
    assert ev.strength_line(rung.resolved, 3) == 3
    assert ev.strength_line(record_v3(MON, None).resolved, 3) == ev.NONE
    frames = tables(journal_morning=journal(entry(MON)))
    rows = ev.card_rows(records(rung), frames, MON, MON)
    assert (rows.iloc[0]["rules_version"], rows.iloc[0]["strength"]) == (3, 3)
    # The replay compares rungs with rungs: rung 3 against rung 1 is lighter.
    assert ev.direction(record_v3(MON, 1).resolved, rung.resolved, 3) == "lighter"
    assert ev.direction(rung.resolved, record_v3(MON, None).resolved, 3) == "lighter"


def test_a_real_version_3_card_gives_its_rung():
    """A card as M15's stage 3 makes it (the planner's facts, not made up by hand): the row's
    strength is its rung."""
    real = record(MON, answers(fatigue=4, stress=4), strength=planner_facts())
    assert real.card.rules_version == 3 and real.resolved["strength"]["rung"] == 2
    frames = tables(journal_morning=journal(entry(MON)))
    rows = ev.card_rows(records(real), frames, MON, MON)
    assert (rows.iloc[0]["rules_version"], rows.iloc[0]["strength"]) == (3, 2)


def test_check_9_reads_the_apps_log_by_hand():
    """Cards of rules version 3, Mon 16 .. Sun 22 Nov; today is Tue 24 Nov.
    16 rung 0, a set at the hard letter        -> not counted (rung 0 is not "1 or more")
    17 rung 1, sets at easy and middle          -> logged, nothing past
    18 rung 1, a set at the hard letter         -> a letter the rung does not allow
    19 rung 3, a set at the middle letter       -> a letter the rung does not allow
    20 rung 2, an extra set at the easy letter  -> past the day's limit
    21 rung 4, a follow-up not counted, and a hard set -> both
    22 rung 2, nothing in the log               -> a rung day without sets in the log
    """
    found = records(*(record_v3(MON + timedelta(days=n), r, number=n + 1)
                      for n, r in enumerate((0, 1, 1, 3, 2, 4, 2))))  # fmt: skip
    log = log_rows(
        (MON, "rm", "hard", None),
        (day("2026-11-17"), "rm", "middle", None),
        (day("2026-11-17"), "follow", "easy", True),
        (day("2026-11-18"), "rm", "hard", None),
        (day("2026-11-19"), "follow", "middle", True),
        (day("2026-11-20"), "range", "easy", None),
        (day("2026-11-20"), "extra", "easy", False),
        (day("2026-11-21"), "follow", "easy", False),
        (day("2026-11-21"), "range", "hard", None),
    )
    check_ins = journal(entry(day("2026-11-15")))
    load = sessions(session(MON, "strength", 1))
    frames = tables(journal_morning=check_ins, session_load=load, strength_log=log,
                    daily_load=observed(*(MON + timedelta(days=n) for n in range(7))))  # fmt: skip
    (stretch,) = evaluate(found, frames, day("2026-11-24")).stretches
    assert stretch.rules_versions == (3,)
    assert stretch.checks[-1] == (
        "Strength rungs (1 or more): 6 days; of the 5 with sets in the app's log, a set at a "
        "letter the rung does not allow on 3, a set past the day's limit on 2."
    )
    # Check 8 reads cards of version 2 or earlier only, so it is not shown here.
    assert not any(line.startswith("Strength steps") for line in stretch.checks)
    without = Tables(frames={k: v for k, v in frames.frames.items() if k != "strength_log"})
    (stretch,) = evaluate(found, without, day("2026-11-24")).stretches
    assert stretch.checks[-1] == f"Strength rungs (1 or more): 6 days; {ev.NO_STRENGTH_LOG}."


def test_a_stretch_with_both_rules_versions_shows_both_checks():
    found = records(record(MON, answers(fatigue=4)), record_v3(day("2026-11-17"), 1, number=2))
    frames = tables(journal_morning=journal(entry(day("2026-11-15"))),
                    session_load=sessions(session(MON, "strength", 1)),
                    mf_workouts=pd.DataFrame({"date": pd.to_datetime(["2026-11-16"])}),
                    mf_sets=pd.DataFrame({"date": pd.to_datetime(["2026-11-16"]),
                                          "set_type": ["standard"], "rir": [0.0]}),
                    strength_log=log_rows((day("2026-11-17"), "rm", "hard", None)))  # fmt: skip
    (stretch,) = evaluate(found, frames, day("2026-11-24")).stretches
    assert stretch.rules_versions == (2, 3)
    assert stretch.checks[-2] == (
        "Strength steps (1 or more): 1 day; a set to failure on 1 of the 1 with a MacroFactor "
        "workout (export to Mon 16 Nov 2026); 0 not yet exported."
    )
    assert stretch.checks[-1] == (
        "Strength rungs (1 or more): 1 day; of the 1 with sets in the app's log, a set at a "
        "letter the rung does not allow on 1, a set past the day's limit on 0."
    )


def switched_stretch():
    """`full_stretch`, with the switch on Mon 28 Dec 2026: weeks 1-6 on rules version 2 and
    weeks 7-12 on version 3, every card at rung 0 (as planned)."""
    found, frames = full_stretch()
    switch = day("2026-12-28")
    for key, found_record in list(found.items()):
        on = date.fromisoformat(key)
        if on >= switch:
            found[key] = record_v3(on, 0, found_record.check_in, found_record.card.id)
    return found, frames


def test_a_stretch_that_holds_two_rules_versions_by_hand():
    """Acceptance 12 (M15): the reading stays over the whole stretch, unchanged; beside it, the
    counts by rules version, with no reading of their own. Worked out from `full_stretch`:
    version 2 (weeks 1-6): done as it said 30 days, too much on 4 Mondays, too light on 6
      Tuesdays -> [4, 20, 6]; Saturdays more than it said -> [0, 6, 0]; strength days (Mon, Wed,
      Fri) 18 -> [4, 14, 0] at 0 steps;
    version 3 (weeks 7-12): 30 days, too light on the Tuesdays of weeks 7-10 -> [0, 26, 4];
      Saturdays [0, 6, 0]; strength days 18 at rung 0 -> [0, 18, 0]."""
    one_version, _frames = full_stretch()
    found, frames = switched_stretch()
    report = evaluate(found, frames, FINISHED_DAY)
    single = evaluate(one_version, frames, FINISHED_DAY)
    one = report.stretches[0]
    assert one.rules_versions == (2, 3)
    assert one.shown["readings"] == single.stretches[0].shown["readings"]  # the reading as fixed
    assert one.shown["counts"] == single.stretches[0].shown["counts"]
    v2, v3 = one.shown["by_version"]["2"], one.shown["by_version"]["3"]
    assert (v2["first"], v2["last"]) == ("2026-11-16", "2026-12-27")
    assert (v3["first"], v3["last"]) == ("2026-12-28", "2027-02-07")
    assert v2["counts"]["coverage"] == {"cards": 42, "check_in": 42, "answered": 42, "missing": 0}
    assert v3["counts"]["coverage"] == {"cards": 42, "check_in": 42, "answered": 42, "missing": 0}
    assert v2["counts"]["vs_card"]["as_said"] == [4, 20, 6]
    assert v3["counts"]["vs_card"]["as_said"] == [0, 26, 4]
    assert v2["counts"]["vs_card"]["more"] == v3["counts"]["vs_card"]["more"] == [0, 6, 0]
    assert v2["counts"]["strength"]["0"] == [4, 14, 0]
    assert v3["counts"]["strength"]["0"] == [0, 18, 0]
    for key in ("vs_card", "strength", "running", "day"):  # the versions add up to the stretch
        for row, total in one.shown["counts"][key].items():
            parts = [v2["counts"][key][row], v3["counts"][key][row]]
            assert [a + b for a, b in zip(*parts, strict=True)] == total
    assert "readings" not in v2 and "readings" not in v3
    assert "by_version" not in single.stretches[0].shown  # one version: no counts by version
    text = ev.render_report(report)
    assert "  Rules version 2, 3; no settings note." in text
    assert "  Rules version 2 alone, Mon 16 Nov 2026 .. Sun 27 Dec 2026 (counts only, no " \
           "reading):" in text  # fmt: skip
    assert "  Rules version 3 alone, Mon 28 Dec 2026 .. Sun 7 Feb 2027 (counts only, no " \
           "reading):" in text  # fmt: skip
    assert "strength, on days with a strength session: 0, as planned 4/32/0;" in text
    assert "strength, on days with a strength session: as MacroFactor plans 4/14/0;" in text
    assert "strength, on days with a strength session: rung 0, as planned 0/18/0;" in text
    assert text.count("Too much:") == 1 and text.count("Too light:") == 1  # one reading each
    single_text = ev.render_report(single)
    assert "alone" not in single_text and "as MacroFactor plans 4/32/0" in single_text


def test_counts_by_version_are_stored_with_a_finished_stretch(tmp_path):
    found, frames = switched_stretch()
    with EvaluationStore(tmp_path / "e.sqlite") as store:
        first = evaluate(found, frames, FINISHED_DAY, store, now="2027-02-09T08:00:00+01:00")
        stored = store.referee_stretch(3, 1)
        later = evaluate(found, frames, day("2027-03-01"), store)
    assert stored is not None and set(stored.figures["by_version"]) == {"2", "3"}
    assert later.stretches[0].shown == first.stretches[0].shown
    assert later.stretches[0].recomputed is None
    assert "Rules version 3 alone" in ev.render_report(later)


def test_version_3_texts_pass_the_wording_checks():
    for report in (evaluate(*switched_stretch(), FINISHED_DAY),):
        text = ev.render_report(report)
        assert CAUSAL.search(text.replace(FOOTER, "")) is None, CAUSAL.search(text)
        assert PERSON_STATE.search(text.replace(FOOTER, "")) is None
