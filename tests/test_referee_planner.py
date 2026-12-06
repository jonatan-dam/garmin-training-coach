"""M15 stage 3 (D106): referee rules version 3. From the strength planner's switch date the
card's strength line is the planner's session and its rung, the same rung the Strength tab's
dose gives; earlier cards stay version 2, and a review of the strength plans can be due on the
card. Made-up data only."""

from __future__ import annotations

import itertools
import re
from datetime import date, datetime, timedelta, timezone

import pytest

from coach.analysis.views import Tables
from coach.config import REPO_ROOT
from coach.recommend import rules, texts
from coach.recommend.card import card_text, changed, make_plan, resolve
from coach.recommend.facts import gather_facts
from coach.recommend.settings import RefereeSettings
from coach.strength import texts as strength_texts
from coach.strength.dose import CONSTANT_KEYS, session_dose
from coach.strength.settings import StrengthSettings
from tests.test_referee_rules import answers, facts_for, planner_facts

THURSDAY = date(2026, 11, 19)
S = RefereeSettings(race_date=None)
STRENGTH_TAB_JS = REPO_ROOT / "journal_app" / "public" / "strength_tab.js"


def plan_for(day: date = THURSDAY, phase: dict | None = None, **changes) -> dict:
    return make_plan(facts_for(day, phase=phase, strength=planner_facts(**changes)), S)


def test_the_version_follows_the_facts():
    before = make_plan(facts_for(THURSDAY), S)
    after = plan_for()
    assert before["rules_version"] == 2 and "planner" not in before["strength"]
    assert after["rules_version"] == rules.PLANNER_FROM == 3
    # Version 4 (D109) only from the first day office micro-sessions are offered.
    assert rules.RULES_VERSION == rules.MICRO_FROM == 4 and "micro" not in after["strength"]
    micro = plan_for(micro_from=THURSDAY.isoformat(), micro_days=[1, 2, 3, 4, 5])
    assert micro["rules_version"] == 4 and micro["strength"]["planner"]["micro"]
    assert after["strength"]["planner"]["session"] == "B"
    assert after["strength"]["planner"]["lines"][2] == "Session B, rung 2: lighter."
    # M9's causes and steps are unchanged: the same base and parts in both versions (D100).
    for key in ("none", "base", "parts", "answer", "illness", "injury", "none_lines"):
        assert after["strength"][key] == before["strength"][key], key
    assert before["strength"]["leg_rule"] == texts.LEG_RULE
    assert after["strength"]["leg_rule"] == texts.LEG_RULE_PLANNER


def test_the_planner_joins_the_facts_from_its_switch_date_only():
    """gather_facts adds the planner's facts from the switch date on: a card for an earlier
    date stays version 2, even when it is made after the switch (acceptance 12)."""
    planner = planner_facts(switch_date="2026-11-19")
    made = THURSDAY - timedelta(days=1)
    at = datetime(2026, 11, 19, 7, tzinfo=timezone(timedelta(hours=1)))
    for day, version in ((made, 2), (THURSDAY, 3), (THURSDAY + timedelta(days=1), 3)):
        facts = gather_facts(Tables(), day, at, strength=planner)
        assert rules.rules_version(facts) == version, day
        assert make_plan(facts, S)["rules_version"] == version
    assert "strength" not in gather_facts(Tables(), THURSDAY, at)  # practice, or off


@pytest.mark.parametrize(
    ("check_in", "rung", "steps"),
    [
        (answers(), 0, 0),
        (answers(fatigue=4), 1, 1),
        (answers(fatigue=4, stress=4), 2, 2),
        (answers(injury_strength="limits"), 2, 2),
        (answers(fatigue=4, injury_strength="limits"), 3, 3),
        (answers(fatigue=5, stress=5, soreness=5, injury_strength="limits"), 4, 5),
    ],
)
def test_the_steps_choose_a_rung(check_in, rung, steps):
    found = resolve(plan_for(), check_in)["strength"]
    assert (found["rung"], found["steps"]) == (rung, steps)
    assert found["text"] == f"Session B, rung {rung}: {strength_texts.RUNG_NAMES[rung]}."
    assert changed(resolve(plan_for(), check_in)) is (rung > 0)


def test_none_has_no_rung_and_counts_as_changed():
    for check_in in (
        answers(illness="below_neck_or_fever"),
        answers(injury_strength="prevents"),
    ):
        found = resolve(plan_for(), check_in)
        assert found["strength"]["none"] and found["strength"]["rung"] is None
        assert found["strength"]["text"].startswith("No strength training today")
        assert changed(found)
    race = make_plan(
        facts_for(date(2026, 11, 17), strength=planner_facts()),
        RefereeSettings(race_date="2026-11-20"),
    )
    assert resolve(race, answers())["strength"]["rung"] is None


def test_the_planners_own_step_and_the_floor_are_named():
    poor = plan_for(poor_steps=1, poor_part="made-up: two poor sessions: 1")
    found = resolve(poor, answers())["strength"]
    assert (found["rung"], found["steps"]) == (1, 1)
    assert found["parts"][-1] == "made-up: two poor sessions: 1"
    soon = plan_for(session_dates=["2026-11-18"])  # the day before: no rest day
    found = resolve(soon, answers())["strength"]
    assert found["rung"] == 4 and found["steps"] == 0
    assert found["parts"][-1] == strength_texts.floor_rest(1)
    three = plan_for(session_dates=["2026-11-13", "2026-11-15", "2026-11-17"])
    assert resolve(three, answers())["strength"]["parts"][-1] == strength_texts.floor_sessions(3, 7)
    rested = plan_for(session_dates=["2026-11-17"])  # a rest day between: no floor
    assert resolve(rested, answers())["strength"]["rung"] == 0
    today = plan_for(session_dates=["2026-11-19"])  # only sessions before the card's date count
    assert resolve(today, answers())["strength"]["rung"] == 0


DOSE_CHECK_INS = [
    None,
    answers(),
    answers(fatigue=4),
    answers(fatigue=4, stress=4, soreness=4),
    answers(illness="above_neck"),
    answers(injury_strength="limits"),
    answers(illness="below_neck_or_fever"),
]


@pytest.mark.parametrize(
    ("phase", "planner"),
    list(
        itertools.product(
            (
                None,
                {"phase": "build", "since": "2026-11-02"},
                {"phase": "peak", "since": "2026-11-02"},
            ),
            (
                {},
                {"poor_steps": 1, "poor_part": "made-up: two poor sessions: 1"},
                {"session_dates": ["2026-11-18"]},
                {"session_dates": ["2026-11-13", "2026-11-15", "2026-11-17"]},
                {"rung_starts": [2, 4, 6, 8]},
                {"max_sessions_7d": 2, "min_rest_days": 2, "session_dates": ["2026-11-17"]},
            ),
        )
    ),
)
def test_the_cards_rung_is_the_strength_tabs(phase, planner):
    """The card's rung equals the dose the Strength tab gives the same session on the same day
    with the same check-in (strength/dose.py), so the two never disagree on what the PC saw."""
    plan = plan_for(phase=phase, **planner)
    facts = planner_facts(**planner)
    first, second, third, fourth = facts["rung_starts"]
    s = StrengthSettings(
        max_sessions_7d=facts["max_sessions_7d"],
        min_rest_days=facts["min_rest_days"],
        rung_1_steps=first,
        rung_2_steps=second,
        rung_3_steps=third,
        rung_4_steps=fourth,
    )
    assert list(s.rung_starts()) == facts["rung_starts"]
    block = plan["strength"]
    constants = {key: block[key] for key in CONSTANT_KEYS}
    days = [
        {"date": plan["date"], "card": True, "none": block["none"], "base": block["base"]}
        | {"parts": block["parts"]}
    ]
    for check_in in DOSE_CHECK_INS:
        card = resolve(plan, check_in)["strength"]
        dose = session_dose(
            constants,
            days,
            plan["cutoffs"],
            THURSDAY,
            check_in,
            s,
            facts["poor_steps"],
            facts["poor_part"],
            facts["session_dates"],
        )
        assert card["none"] == dose.none
        if dose.none:
            assert card["rung"] is None and card["text"] == dose.text
        else:
            assert (card["rung"], card["steps"], card["parts"]) == (
                dose.rung,
                dose.steps,
                dose.parts,
            )


def test_the_info_lines_under_the_planner():
    """From the switch the MacroFactor export line goes (the sets come from the app's log), and
    the override counter names the planned strength session."""
    before = make_plan(
        facts_for(
            THURSDAY, workouts_last_date="2026-11-17", changed_last_7=[True, False] + [None] * 5
        ),
        S,
    )
    after = make_plan(
        facts_for(
            THURSDAY,
            workouts_last_date="2026-11-17",
            changed_last_7=[True, False] + [None] * 5,
            strength=planner_facts(),
        ),
        S,
    )
    assert any(line.startswith("MacroFactor workouts exported") for line in before["info"])
    assert not any("MacroFactor" in line for line in after["info"])
    assert texts.changed_count(1, 2) in before["info"]
    assert texts.changed_count(1, 2, planner=True) in after["info"]
    assert "the planned strength session on 1 of the last 2 days" in " ".join(after["info"])
    without = make_plan(facts_for(THURSDAY, strength=planner_facts()), S)
    assert texts.NO_WORKOUTS not in without["info"]


def due(day: date, **changes) -> str | None:
    planner = planner_facts(**{"switch_date": "2026-11-02", **changes.pop("planner", {})})
    return rules.strength_review_due(facts_for(day, strength=planner, **changes))


def test_a_strength_review_is_due_after_4_and_12_weeks_until_one_is_done():
    switch = date(2026, 11, 2)
    assert due(switch + timedelta(weeks=4, days=-1)) is None
    assert due(switch + timedelta(weeks=4)) == "4 weeks since the switch"
    reviewed = {"last_review": (switch + timedelta(weeks=4)).isoformat()}
    assert due(switch + timedelta(weeks=5), planner=reviewed) is None
    late = {"last_review": (switch + timedelta(weeks=3)).isoformat()}  # before it was due
    assert due(switch + timedelta(weeks=5), planner=late) == "4 weeks since the switch"
    assert due(switch + timedelta(weeks=12), planner=reviewed) == "12 weeks since the switch"
    assert due(switch + timedelta(weeks=13)) == "12 weeks since the switch"
    other = {"review_weeks": [2]}
    assert due(switch + timedelta(weeks=2), planner=other) == "2 weeks since the switch"


def test_a_strength_review_is_due_at_a_phase_change_after_the_switch():
    day = date(2026, 11, 19)
    assert due(day, last_phase_change="2026-11-10") == "Garmin's phase changed"
    assert due(day, last_phase_change="2026-11-02") is None  # on the switch day: nothing yet
    assert due(day, last_phase_change="2026-10-20") is None  # before the switch
    done = {"last_review": "2026-11-12"}
    assert due(day, last_phase_change="2026-11-10", planner=done) is None
    assert rules.strength_review_due(facts_for(day)) is None  # before the switch: never


def test_the_review_line_is_on_the_card_and_m9s_own_stays():
    facts = facts_for(
        date(2026, 11, 30),
        first_card="2026-10-01",
        strength=planner_facts(),
    )
    info = make_plan(facts, S)["info"]
    assert texts.strength_review_due("4 weeks since the switch") in info
    assert texts.review_due("4 weeks of cards") in info  # M9's review, as before
    assert "`coach strength review`" in texts.strength_review_due("x")


def test_the_card_as_text_under_the_planner():
    plan = plan_for(phase={"phase": "build", "since": "2026-11-02"})
    text = card_text(resolve(plan, answers(soreness=4)), "Today, Thu 19 Nov")
    strength = text.split("Strength  ", 1)[1].splitlines()
    assert strength[0] == "Session B, rung 2: lighter."
    assert strength[1].strip().startswith("Garmin's phase: build")
    assert strength[2].strip() == "your check-in: soreness 4: 1"
    assert strength[3].strip() == texts.LEG_RULE_PLANNER


def test_the_rung_names_are_the_strength_tabs():
    source = STRENGTH_TAB_JS.read_text(encoding="utf-8")
    block = re.search(r"const RUNG_NAMES = \[(.*?)\];", source, re.S).group(1)
    assert tuple(re.findall(r'"([^"]+)"', block)) == strength_texts.RUNG_NAMES
