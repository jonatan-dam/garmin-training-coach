"""M15 acceptance 4: the dose. M9's causes give their unchanged steps, the steps choose a rung,
steps add up to the floor, the none rules hold, the leg question and the two added causes work,
and the phone never takes another day's card. Made-up facts only."""

from __future__ import annotations

import json
import os
from datetime import date, timedelta

import pytest

from coach.config import REPO_ROOT
from coach.recommend import rules as referee_rules
from coach.recommend.card import make_plan, resolve
from coach.recommend.settings import RefereeSettings
from coach.strength import texts
from coach.strength.dose import CONSTANT_KEYS, _phase_day, day_for, lift_rung, session_dose
from coach.strength.settings import StrengthSettings
from tests.test_referee_rules import answers, facts_for, span

DAY = date(2026, 11, 17)
S = StrengthSettings()
NO_RACE = RefereeSettings(race_date=None)


def dose_of(plan: dict) -> tuple[dict, list[dict]]:
    """The snapshot's dose for one card, as `dose.dose_days` writes it."""
    block = plan["strength"]
    constants = {key: block[key] for key in CONSTANT_KEYS}
    day = {
        "date": plan["date"],
        "card": True,
        "none": block["none"],
        "base": block["base"],
        "parts": list(block["parts"]),
    }
    return constants, [day]


FACTS = {
    "base": (facts_for(), NO_RACE),
    "build": (facts_for(phase={"phase": "build", "since": "2026-11-02"}), NO_RACE),
    "build, a hard stretch": (
        facts_for(phase={"phase": "build", "since": "2026-11-02"}, check_in=span(1, 4, 1)),
        NO_RACE,
    ),
    "taper": (facts_for(), RefereeSettings(race_date="2026-11-25")),
    "race week": (facts_for(), RefereeSettings(race_date="2026-11-20")),
}
CHECK_INS = [
    None,
    answers(),
    *[
        answers(**{scale: at})
        for scale, at in (
            ("recovery", 3),
            ("sleep_quality", 2),
            ("fatigue", 4),
            ("soreness", 4),
            ("stress", 4),
        )
    ],
    *[
        answers(**{scale: short})
        for scale, short in (
            ("recovery", 4),
            ("sleep_quality", 3),
            ("fatigue", 3),
            ("soreness", 3),
            ("stress", 3),
        )
    ],
    answers(illness="above_neck"),
    answers(illness="below_neck_or_fever"),
    answers(injury_strength="limits"),
    answers(injury_strength="prevents"),
    answers(recovery=0, sleep_quality=1, fatigue=5, soreness=5, stress=5),
]


@pytest.mark.parametrize("name", list(FACTS))
@pytest.mark.parametrize("check_in", range(len(CHECK_INS)))
def test_m9s_causes_give_their_unchanged_steps(name, check_in):
    facts, settings = FACTS[name]
    plan = make_plan(facts, settings)
    constants, days = dose_of(plan)
    found = CHECK_INS[check_in]
    dose = session_dose(constants, days, referee_rules.cutoffs(), DAY, found, S)
    m9 = resolve(plan, found)["strength"]
    assert dose.none == m9["none"]
    if not m9["none"]:
        assert dose.steps == m9["steps"]
        assert dose.rung == min(m9["steps"], 4)
        assert dose.parts == m9["parts"]
    else:
        assert dose.rung is None and dose.text == m9["text"]


def test_the_rungs_by_steps():
    assert [S.rung_for(steps) for steps in range(8)] == [0, 1, 2, 3, 4, 4, 4, 4]
    sharper = StrengthSettings(rung_3_steps=2)  # M9's sharper drop: rung 3 from 2 steps
    assert [sharper.rung_for(steps) for steps in range(5)] == [0, 1, 3, 3, 4]


def test_steps_add_up_to_the_floor():
    plan = make_plan(FACTS["build, a hard stretch"][0], NO_RACE)  # phase 1 + stretch 1
    constants, days = dose_of(plan)
    found = answers(fatigue=4, soreness=4, stress=4)  # 3 more
    dose = session_dose(constants, days, referee_rules.cutoffs(), DAY, found, S)
    assert (dose.steps, dose.rung) == (5, 4)


def test_two_poor_sessions_add_a_step():
    constants, days = dose_of(make_plan(FACTS["build"][0], NO_RACE))
    plain = session_dose(constants, days, referee_rules.cutoffs(), DAY, answers(), S)
    poor = session_dose(constants, days, referee_rules.cutoffs(), DAY, answers(), S, 1, "poor: 1")
    assert (plain.steps, plain.rung) == (1, 1)
    assert (poor.steps, poor.rung) == (2, 2) and poor.parts[-1] == "poor: 1"


@pytest.mark.parametrize(
    ("before", "rung", "part"),
    [
        ((), 1, None),
        ((-3,), 1, None),  # a rest day between: the planned rung
        ((-1,), 4, texts.floor_rest(1)),  # yesterday: no rest day, the floor
        ((-6, -4, -2), 4, texts.floor_sessions(3, 7)),  # three in the 7 days before: the floor
        ((-7, -4, -2), 1, None),  # the one 7 days ago is outside the window
    ],
)
def test_a_session_too_soon_starts_at_the_floor(before, rung, part):
    constants, days = dose_of(make_plan(FACTS["build"][0], NO_RACE))
    dates = [(DAY + timedelta(days=d)).isoformat() for d in before]
    dose = session_dose(constants, days, referee_rules.cutoffs(), DAY, answers(), S, 0, None, dates)
    assert dose.rung == rung
    if part:
        assert dose.parts[-1] == part
    relaxed = StrengthSettings(min_rest_days=0, max_sessions_7d=7)
    assert (
        session_dose(
            constants, days, referee_rules.cutoffs(), DAY, answers(), relaxed, 0, None, dates
        ).rung
        == 1
    )


def test_the_leg_question_and_a_heavy_warm_up():
    assert lift_rung(1, 1, lower=True, leg="yes", heavy=False, s=S) == 4
    assert lift_rung(1, 1, lower=False, leg="yes", heavy=False, s=S) == 1
    assert lift_rung(1, 1, lower=True, leg="no", heavy=False, s=S) == 1
    assert lift_rung(1, 1, lower=False, leg="no", heavy=True, s=S) == 2  # one more step
    assert lift_rung(4, 4, lower=False, leg="no", heavy=True, s=S) == 4
    off = StrengthSettings(heavy_warm_up=False)
    assert lift_rung(1, 1, lower=False, leg="no", heavy=True, s=off) == 1


def test_never_another_days_card():
    plan = make_plan(FACTS["build, a hard stretch"][0], NO_RACE)  # 2 steps for 17 Nov
    constants, days = dose_of(plan)
    # The next day has no entry of its own: the last day's phase alone, never its causes.
    entry, info = day_for(days, DAY + timedelta(days=1))
    assert entry["date"] == (DAY + timedelta(days=1)).isoformat()
    assert entry["base"] == 2 and len(entry["parts"]) == 1  # the phase part only
    assert info == [texts.NO_DAY_DOSE, texts.NO_PHASE_DAY]
    entry, _ = day_for(days, DAY - timedelta(days=1))
    assert entry is None
    dose = session_dose(constants, days, referee_rules.cutoffs(), DAY - timedelta(days=1), None, S)
    assert dose.none and dose.rung is None


def test_phase_days_for_the_pc_off():
    s = RefereeSettings(race_date="2026-12-10")
    build = {"phase": "build", "since": "2026-11-02"}
    assert _phase_day(date(2026, 11, 20), build, s)["base"] == 1
    taper = _phase_day(date(2026, 11, 27), build, s)  # 13 days before the race: the taper
    assert taper["base"] == 2 and "taper" in taper["parts"][0]
    race = _phase_day(date(2026, 12, 8), build, s)
    assert race["none"] and race["parts"] == []
    assert _phase_day(date(2026, 11, 20), None, NO_RACE)["base"] == 0


def test_without_a_check_in_it_says_so():
    constants, days = dose_of(make_plan(FACTS["build"][0], NO_RACE))
    dose = session_dose(constants, days, referee_rules.cutoffs(), DAY, None, S)
    assert texts.NO_CHECK_IN in dose.info and dose.rung == 1


# --- the shared fixture for the phone's dose (journal_app/public/strength.js) -----------------

DOSE_FIXTURE = REPO_ROOT / "journal_app" / "test" / "fixtures" / "strength_dose.json"
PHONE_TEXTS = {
    "no_day_dose": texts.NO_DAY_DOSE,
    "no_phase_day": texts.NO_PHASE_DAY,
    "no_check_in": texts.NO_CHECK_IN,
    "no_plan_day": texts.NO_PLAN_DAY,
    "floor_sessions": texts.FLOOR_SESSIONS,
    "floor_rest_one": texts.FLOOR_REST_ONE,
    "floor_rest": texts.FLOOR_REST,
}


def dose_cases() -> list[dict]:
    cases = []
    context = {
        "rung_starts": list(S.rung_starts()),
        "max_sessions_7d": S.max_sessions_7d,
        "min_rest_days": S.min_rest_days,
    }
    for name, (facts, settings) in FACTS.items():
        constants, days = dose_of(make_plan(facts, settings))
        phase_day = _phase_day(DAY + timedelta(days=2), facts["phase"], settings)
        days = days + [phase_day]
        block = {
            "dose": constants,
            "days": days,
            "cutoffs": referee_rules.cutoffs(),
            "context": context,
            "texts": PHONE_TEXTS,
        }
        for offset in (-1, 0, 1, 2, 5):
            day = DAY + timedelta(days=offset)
            for check_in in CHECK_INS if offset == 0 else CHECK_INS[:2]:
                variants = [((0, None), [])]
                if offset == 0 and name == "build":
                    variants += [
                        ((1, "poor: 1"), []),
                        ((0, None), [(day - timedelta(days=1)).isoformat()]),
                        ((0, None), [(day - timedelta(days=d)).isoformat() for d in (2, 4, 6)]),
                        ((0, None), [(day - timedelta(days=d)).isoformat() for d in (3, 5, 7)]),
                    ]
                for poor, dates in variants:
                    found = session_dose(
                        constants,
                        days,
                        referee_rules.cutoffs(),
                        day,
                        check_in,
                        S,
                        poor[0],
                        poor[1],
                        dates,
                    )
                    cases.append(
                        {
                            "facts": name,
                            "day": day.isoformat(),
                            "answers": check_in,
                            "poor_steps": poor[0],
                            "poor_part": poor[1],
                            "dates": dates,
                            "expected": {
                                "none": found.none,
                                "text": found.text,
                                "steps": found.steps,
                                "rung": found.rung,
                                "parts": found.parts,
                                "info": found.info,
                            },
                        }
                    )
        cases[-1]["block"] = block  # one copy per facts, on its last case
    return cases


def test_shared_dose_fixture_is_current():
    """The phone's tests read this file. Rewrite it with COACH_WRITE_FIXTURES=1."""
    cases = dose_cases()
    blocks = {c["facts"]: c.pop("block") for c in cases if "block" in c}
    fixture = {"blocks": blocks, "cases": cases}
    if os.environ.get("COACH_WRITE_FIXTURES") == "1":
        DOSE_FIXTURE.write_text(
            '{"blocks":'
            + json.dumps(blocks, ensure_ascii=False, separators=(",", ":"))
            + ',\n"cases":[\n'
            + ",\n".join(json.dumps(c, ensure_ascii=False, separators=(",", ":")) for c in cases)
            + "\n]}\n",
            encoding="utf-8",
        )
    assert json.loads(DOSE_FIXTURE.read_text(encoding="utf-8")) == fixture
    assert {c["expected"]["rung"] for c in cases} == {None, 0, 1, 2, 3, 4}
