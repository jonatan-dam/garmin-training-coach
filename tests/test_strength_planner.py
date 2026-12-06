"""M15 acceptance 3 and 6: the planner on the made-up rules, hand-computed, and the principle
over many random made-up histories. Nothing here is real or anyone's program.

The made-up rules (tests/fixtures/strength) in short: tier-1 RMs 1–5, tier-2 RMs 3–12; the RM
aims at the middle letter after 3 rated sessions at the easy one; tier 1 at RM 4 follows with
"twos" after the easy letter (goal 3, at most 4 with the cap of one beyond) and "ones" after
the others (goal 4, at most 5); tier 2 at RM 8 with "most sets" after easy (goal 3) and "part
sets" after the others (goal 5). Grades at tier 1, RM 4: 0–2 low, 3 fine, 4 full, 5+ over;
tier 2: 0–2 low, 3–4 fine, 5 full, 6+ over.
"""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import date, timedelta

import pytest

from coach.strength.engine import letter_target
from coach.strength.log import SetDone
from coach.strength.planner import (
    due_dates,
    initial_state,
    lift_states,
    make_plans,
    poor_session,
    prescribe,
    warm_up,
)
from coach.strength.settings import StrengthSettings
from tests.strength_data import DAY, S, lift, lifts, range_lift, rm_lift, rules, session

R = rules()
ONE = lift("Lift One", R)  # tier 1, RM 4, 2.5 kg steps, estimate 80
TWO = lift("Lift Two", R)  # tier 2, RM 8, 2.5 kg steps, estimate 50
THREE = lift("Lift Three", R)  # tier 3, 9–13 reps, 1 kg steps, estimate 20


def state_after(found, *sessions, s: StrengthSettings = S):
    return lift_states([found], list(sessions), R, s)[found.lift]


def on(days: int):
    return DAY + timedelta(days=days)


def planned(plans, name: str) -> dict:
    """A lift's prescription, wherever its session is in the rotation."""
    return next(x for s in plans.sessions for x in s["lifts"] if x["lift"] == name)


def test_a_lift_continues_from_the_weight_used():
    """A tier-3 lift planned at 20 kg and done at 30 kg within its range: held at 30 kg."""
    three = lift("Lift Three", R)
    used = replace(
        range_lift(kg=20.0, reps=(10, 11)),
        sets=tuple(SetDone("range", 30.0, r, "middle") for r in (10, 11)),
    )
    plans = make_plans(R, S, [three], [session(DAY, used)], DAY + timedelta(days=2))
    assert planned(plans, "Lift Three")["kg"] == 30.0


def test_a_tier_3_lift_plans_its_own_set_count():
    three = lift("Lift Three", R)
    assert planned(make_plans(R, S, [three], [], DAY), "Lift Three")["sets"] == 2  # the low end
    own = replace(three, sets=4)
    assert planned(make_plans(R, S, [own], [], DAY), "Lift Three")["sets"] == 4


# --- estimates and the first sessions (J8) ----------------------------------------------------


def test_a_new_lift_starts_from_its_estimate_at_the_easy_letter():
    plans = make_plans(R, S, lifts(R), [], DAY)
    first = plans.sessions[0]["lifts"][0]
    assert (first["lift"], first["kg"], first["reps"], first["letter"]) == (
        "Lift One",
        80.0,
        4,
        "easy",
    )
    assert first["estimate"] is True
    assert first["reasons"][0].startswith("a starting estimate until a rated RM replaces it")
    branches = {b["letter"]: (b["kind"], b["reps"], b["goal"], b["cap"]) for b in first["branches"]}
    assert branches == {
        "easy": ("twos", 2, 3, 4),
        "middle": ("ones", 1, 4, 5),
        "hard": ("ones", 1, 4, 5),
    }
    two = plans.sessions[0]["lifts"][1]
    assert {b["letter"]: (b["kind"], b["reps"], b["goal"], b["cap"]) for b in two["branches"]} == {
        "easy": ("most", 6, 3, 4),
        "middle": ("part", 3, 5, 6),
        "hard": ("short", 2, 5, 6),  # the part rows, one rep fewer per set
    }


def test_a_rated_rm_replaces_the_estimate_and_three_rated_sessions_end_the_easy_letter():
    logged = rm_lift(target="easy", rm=(4, "easy"), follow=3, rm_kg=82.5)
    st = state_after(ONE, session(DAY, logged))
    assert st.estimate is False and st.kg == 82.5 and st.rated == 1
    sessions = [
        session(on(3 * i), rm_lift(target="easy", rm=(4, "easy"), follow=2)) for i in range(3)
    ]
    plans = make_plans(R, S, [ONE], sessions[:2], on(8))
    assert planned(plans, "Lift One")["letter"] == "easy"
    plans = make_plans(R, S, [ONE], sessions, on(10))
    assert planned(plans, "Lift One")["letter"] == "middle"


def test_without_an_estimate_the_rm_is_found():
    nine = lift("Lift Nine", R)
    assert initial_state(nine, R).kg is None
    plans = make_plans(R, S, [lift("Lift Seven", R), nine], [], DAY)
    z = plans.sessions[0]
    assert z["lifts"][1]["kg"] is None and z["lifts"][1]["warmup"] == []


# --- grades and next steps --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("follow", "reps", "extra", "change"),
    [
        (2, 4, 1, "one more follow-up set"),  # low: one more follow-up next time
        (3, 5, 0, "one more rep on the RM"),  # fine: by phase, accumulating: more reps
        (4, 5, 0, "one more rep on the RM"),  # full: by phase, the same
        (5, 5, 0, "one more rep on the RM"),  # over: more reps
    ],
)
def test_tier_one_grades(follow, reps, extra, change):
    st = state_after(ONE, session(DAY, rm_lift(target="easy", rm=(4, "easy"), follow=follow)))
    assert (st.kg, st.reps, st.extra, st.change) == (80.0, reps, extra, change)


@pytest.mark.parametrize(
    ("follow", "kg", "reps", "extra"),
    [
        (2, 47.5, 8, 0),  # low: one increment lighter
        (3, 50.0, 8, 0),  # fine: hold
        (5, 50.0, 8, 1),  # full: one more follow-up
        (6, 50.0, 9, 0),  # over: by phase, accumulating: more reps
    ],
)
def test_tier_two_grades(follow, kg, reps, extra):
    logged = rm_lift(
        "Lift Two",
        tier=2,
        kg=50.0,
        reps=8,
        goal=5,
        cap=6,
        rm=(8, "middle"),
        target="middle",
        follow=follow,
    )
    st = state_after(TWO, session(DAY, logged))
    assert (st.kg, st.reps, st.extra) == (kg, reps, extra)


def test_sets_past_a_cap_never_count():
    # 7 follow-ups logged against a cap of 4: graded as 4 (full), not 7 (over); extras never.
    logged = rm_lift(rm=(4, "middle"), follow=7, cap=4, extra=3)
    assert logged.counted == 4
    st = state_after(ONE, session(DAY, logged))
    assert st.previous[3] == 4


# --- off target -------------------------------------------------------------------------------


def test_a_missed_rm_holds_and_three_misses_in_a_row_go_lighter():
    missed = [session(on(3 * i), rm_lift(rm=(3, "hard"))) for i in range(3)]
    st = state_after(ONE, *missed[:2])
    assert (st.kg, st.reps, st.misses) == (80.0, 4, 2)
    assert st.change == "the RM's reps were missed: the same weight and target (J11)"
    st = state_after(ONE, *missed)
    assert (st.kg, st.reps, st.misses) == (77.5, 4, 0)


@pytest.mark.parametrize(
    "logged",
    [
        rm_lift(rm=(4, "hard")),  # harder than the middle target
        rm_lift(rm=(4, "middle"), form=True),  # broken form counts as the hard letter
        rm_lift(rm=(4, "middle"), draining=True),  # "draining" counts as harder
    ],
)
def test_harder_holds_and_three_in_a_row_cut_the_reps(logged):
    one = state_after(ONE, session(DAY, logged))
    assert (one.kg, one.reps, one.change) == (80.0, 4, "harder than planned: the same plan (J1)")
    three = state_after(ONE, *[session(on(3 * i), logged) for i in range(3)])
    assert (three.kg, three.reps) == (80.0, 2)  # 4 − the made-up cut of 2, still a tier-1 RM


def test_far_easier_jumps_further_next_time():
    st = state_after(ONE, session(DAY, rm_lift(rm=(4, "easy"), target="easy", left4=True)))
    assert st.kg == 87.5  # 80 + 3 made-up increments of 2.5
    assert "3 increments heavier" in st.change


# --- the pace (D104) --------------------------------------------------------------------------


def test_a_load_increase_at_most_once_in_seven_days():
    jump = rm_lift(rm=(4, "easy"), target="easy", left4=True)
    again = rm_lift(kg=87.5, rm=(4, "easy"), target="easy", left4=True)  # the new prescription
    st = state_after(ONE, session(DAY, jump), session(on(3), again))
    assert st.kg == 87.5
    assert st.change.startswith("a load increase at most once in 7 days")
    st = state_after(ONE, session(DAY, jump), session(on(7), again))
    assert st.kg == 95.0


def test_more_reps_at_most_every_other_session():
    def over(reps):
        return rm_lift(
            "Lift Two", tier=2, kg=50.0, reps=reps, goal=5, cap=6, rm=(reps, "middle"), follow=6
        )

    first, second, third = session(DAY, over(8)), session(on(3), over(9)), session(on(6), over(9))
    assert state_after(TWO, first).reps == 9
    st = state_after(TWO, first, second)
    assert st.reps == 9 and st.change.startswith("more reps at most every 2 sessions")
    assert state_after(TWO, first, second, third).reps == 10


# --- phases (J4, J13) -------------------------------------------------------------------------


def test_accumulating_builds_reps_then_sets_then_switches_after_its_minimum():
    # Over at RM 5 (the top of tier 1's bands): no more reps; one more follow-up up to the
    # limit (ones at RM 5: goal 5, limit 7), then, from 3 weeks, the switch: 5 − 1 reps at
    # 3 increments heavier, intensifying.
    logged = rm_lift(reps=5, rm=(5, "middle"), follow=6, cap=6)
    early = [session(on(day), logged) for day in (0, 4, 8, 14)]
    st = state_after(ONE, *early)
    assert (st.reps, st.extra, st.phase) == (5, 2, "accumulating")
    assert st.change == "the same plan"  # no more sets, and the phase is under 3 weeks old
    st = state_after(ONE, *early, session(on(21), logged))
    assert (st.kg, st.reps, st.extra, st.phase) == (87.5, 4, 0, "intensifying")
    assert st.change == "accumulating done: 4 reps at 3 increments heavier (J4)"


def test_no_switch_during_reentry():
    logged = rm_lift(reps=5, rm=(5, "middle"), follow=6, cap=6)
    early = [session(on(day), logged) for day in (0, 4, 8)]
    st = state_after(ONE, *early, session(on(23), logged))  # 15 days after the last: re-entry
    assert (st.kg, st.reps, st.phase) == (80.0, 5, "accumulating")


def test_intensifying_adds_load_and_ends_after_three_at_the_lowest_good_grade():
    to_switch = rm_lift(reps=5, rm=(5, "middle"), follow=6, cap=6)
    start = [session(on(day), to_switch) for day in (0, 4, 8, 14, 21)]
    full = rm_lift(kg=87.5, reps=4, rm=(4, "middle"), follow=4)  # full: by phase → heavier
    st = state_after(ONE, *start, session(on(28), full))
    assert (st.kg, st.phase) == (90.0, "intensifying")
    fine = rm_lift(kg=90.0, reps=4, rm=(4, "middle"), follow=3)  # fine, the lowest good
    later = [session(on(35 + 7 * i), fine) for i in range(3)]
    st = state_after(ONE, *start, session(on(28), full), *later[:2])
    assert st.phase == "intensifying" and st.lowest_good == 2
    st = state_after(ONE, *start, session(on(28), full), *later)
    assert st.phase == "accumulating"
    assert st.change == "intensifying done after 3 sessions at the lowest good grade (J13)"


def test_a_stall_takes_the_grades_stalling_step():
    fine = rm_lift("Lift Two", tier=2, kg=50.0, reps=8, goal=5, cap=6, rm=(8, "middle"), follow=3)
    st = state_after(TWO, *[session(on(3 * i), fine) for i in range(4)])
    assert st.no_progress == 3
    assert st.extra == 1  # fine holds, but a stalling lift at fine gets one more follow-up


# --- held sessions, pain, re-entry (J9) -------------------------------------------------------


@pytest.mark.parametrize("rung", [2, 3, 4])
def test_a_session_at_rung_two_or_more_moves_nothing(rung):
    jump = rm_lift(rung=rung, rm=(4, "easy"), target="easy", left4=True, follow=5)
    st = state_after(ONE, session(DAY, jump))
    base = initial_state(ONE, R)
    assert (st.kg, st.reps, st.extra, st.misses, st.harder, st.rated) == (
        base.kg,
        base.reps,
        base.extra,
        base.misses,
        base.harder,
        base.rated,
    )
    assert st.change == "a session at rung 2 or more: the same plan (held)"


def test_pain_moves_nothing():
    hurt = rm_lift(rm=(4, "easy"), target="easy", left4=True, ended="pain")
    st = state_after(ONE, session(DAY, hurt))
    assert (st.kg, st.reps) == (80.0, 4) and st.change == "pain ended the lift: the same plan"


def test_reentry_after_fourteen_and_twenty_eight_days():
    rated = [session(on(3 * i), rm_lift(rm=(4, "middle"), follow=3)) for i in range(3)]
    st = state_after(ONE, *rated)
    last = on(6)

    def plan(days: int) -> dict:
        return prescribe(ONE, st, last + timedelta(days=days), R, S, False)

    # 13 days after the last session: a normal plan, with the gap variants prepared.
    assert plan(13)["letter"] == "middle" and plan(13)["reentry"] is False
    assert plan(13)["gap_easy_from"] == (last + timedelta(days=14)).isoformat()
    assert plan(13)["gap_lighter_from"] == (last + timedelta(days=28)).isoformat()
    assert plan(13)["lighter_kg"] == plan(13)["kg"] - 2.5
    # 14 days: the easy letter, the same weight.
    assert (plan(14)["letter"], plan(14)["kg"], plan(14)["reentry"]) == ("easy", st.kg, True)
    assert "14 days since this lift" in plan(14)["reasons"][-1]
    assert "gap_easy_from" not in plan(14)
    # 28 days: also one increment lighter.
    assert (plan(28)["letter"], plan(28)["kg"]) == ("easy", st.kg - 2.5)
    # And the rotation plans it so when the session falls that late.
    found = planned(make_plans(R, S, [ONE], rated, last + timedelta(days=28)), "Lift One")
    assert (found["letter"], found["kg"]) == ("easy", st.kg - 2.5)


def test_reentry_sessions_add_no_load():
    rated = [session(on(3 * i), rm_lift(rm=(4, "middle"), follow=2)) for i in range(3)]
    jump = rm_lift(rm=(4, "easy"), target="easy", left4=True)
    back = on(6 + 20)
    st = state_after(ONE, *rated, session(back, jump))
    assert st.kg == 80.0 and st.change == "re-entry: no load increase (J9)"
    st = state_after(ONE, *rated, session(back, jump), session(back + timedelta(days=3), jump))
    assert st.kg == 80.0 and st.reentry_left == 0  # two re-entry sessions
    st = state_after(ONE, *rated, session(back, jump), session(on(29), jump), session(on(36), jump))
    assert st.kg == 87.5  # after them, the jump again


# --- tier 3 range sets ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reps", "kg"),
    [
        ((13, 13, 14), 21.0),  # total 40 ≥ 3 × 13 + 4 − 3? no: 40 < 43, but every set at the top
        ((15, 15, 15), 21.0),  # 45 ≥ 3 × 13 + 4: too light
        ((9, 9, 5), 19.0),  # 23 ≤ 3 × 9 − 4: too heavy
        ((12, 11, 10), 20.0),  # inside: hold
    ],
)
def test_range_sets_next_load(reps, kg):
    st = state_after(THREE, session(DAY, range_lift(reps=reps)))
    assert st.kg == kg


def test_range_plan_at_the_low_end_of_its_sets():
    plan = make_plans(R, S, [THREE], [], DAY).sessions[0]["lifts"][0]
    assert (plan["sets"], plan["range"], plan["letter"], plan["warmup"]) == (
        2,
        [9, 13],
        "middle",
        [],
    )
    high = make_plans(R, StrengthSettings(tier3_low_end=False), [THREE], [], DAY)
    assert high.sessions[0]["lifts"][0]["sets"] == 5


# --- warm-ups, rotation, poor sessions --------------------------------------------------------


def test_warm_up_ladders():
    plain = R.plain_ladder  # made up: 30, 55, 80 % for 6, 4, 2 reps; floor 15 kg
    assert warm_up(80.0, plain, 15.0, 2.5) == [
        {"kg": 22.5, "reps": 6},
        {"kg": 42.5, "reps": 4},
        {"kg": 62.5, "reps": 2},
    ]
    # Light weights: the floor, and no weight twice.
    assert warm_up(20.0, plain, 15.0, 2.5) == [{"kg": 15.0, "reps": 6}]
    assert warm_up(None, plain, 15.0, 2.5) == []
    four = make_plans(R, S, lifts(R), [], DAY).sessions[1]["lifts"][0]
    assert four["lift"] == "Lift Four" and four["warmup"] == [
        {"kg": 22.5, "reps": 5},
        {"kg": 40.0, "reps": 2},
    ]  # its own ladder: 40 % and 70 % of 60, rounded down to 2.5 kg
    eight = make_plans(R, S, lifts(R), [], DAY).sessions[2]["lifts"][1]
    assert eight["added_load"] is True and eight["warmup"] == []


def test_the_rotation_by_sessions_done_not_by_weekday():
    plans = make_plans(R, S, lifts(R), [], DAY)
    assert [(s["session"], s["due"]) for s in plans.sessions] == [
        ("X", "2026-12-01"),
        ("Y", "2026-12-03"),
        ("Z", "2026-12-05"),
    ]
    done = [session(DAY, rm_lift(), key="X")]
    plans = make_plans(R, S, lifts(R), done, on(5))
    assert [s["session"] for s in plans.sessions] == ["Y", "Z", "X"]
    assert plans.sessions[0]["due"] == on(5).isoformat()


def test_never_more_than_three_planned_sessions_in_seven_days():
    found = due_dates(("X", "Y", "Z"), [DAY, on(2), on(4)], "Z", on(5), S)
    # Three sessions in the 7 days before day 6 (days 0, 2, 4): the next waits for day 7.
    assert found[0] == ("X", on(7))


def test_two_poor_sessions_in_a_row_add_a_step():
    poor = session(
        DAY, rm_lift(rm=(4, "hard")), rm_lift("Lift Two", tier=2, rm=(7, "middle"), reps=8)
    )
    fine = session(on(3), rm_lift(rm=(4, "middle")))
    tier3 = R.tiers[3].letter
    assert poor_session(poor, 2, tier3) and not poor_session(fine, 2, tier3)
    assert make_plans(R, S, lifts(R), [poor], on(5)).poor_steps == 0
    two = make_plans(R, S, lifts(R), [poor, session(on(3), *poor.lifts)], on(5))
    assert two.poor_steps == 1 and two.poor_part.startswith("the last 2 sessions")
    off = make_plans(
        R,
        StrengthSettings(poor_sessions=False),
        lifts(R),
        [poor, session(on(3), *poor.lifts)],
        on(5),
    )
    assert off.poor_steps == 0


# --- the principle over random histories (acceptance 6) ---------------------------------------


def random_lift(rng: random.Random, found, plan: dict, rung: int):
    """A made-up result for a lift, logged against its prescription as the phone would."""
    target = letter_target(plan["letter"], rung)
    if found.tier == 3:
        count = rng.randint(1, 5)
        reps = tuple(rng.randint(3, 20) for _ in range(count))
        letters = tuple(rng.choice(("easy", "middle", "hard")) for _ in range(count))
        return range_lift(
            found.lift,
            rung=rung,
            target=target,
            kg=plan["kg"] or 10.0,
            span=tuple(plan["range"]),
            reps=reps,
            letters=letters,
        )
    reps = plan["reps"]
    rm = None if rung >= 3 else (rng.randint(0, reps + 1), rng.choice(("easy", "middle", "hard")))
    taps = {k: True for k in ("form", "left4", "draining") if rng.random() < 0.15}
    return rm_lift(
        found.lift,
        tier=found.tier,
        rung=rung,
        target=target,
        kg=plan["kg"],
        reps=reps,
        rm=rm,
        follow=rng.randint(0, 8),
        cap=rng.randint(1, 7),
        extra=rng.randint(0, 2),
        ended=rng.choice(("done",) * 9 + ("pain",)),
        **taps,
    )


@pytest.mark.parametrize("seed", range(40))
def test_the_principle_over_random_histories(seed):
    rng = random.Random(seed)
    every = lifts(R)
    history, day = [], DAY
    for _ in range(rng.randint(5, 30)):
        day += timedelta(days=rng.choice((1, 2, 2, 3, 3, 4, 7, 15, 30)))
        key = rng.choice(R.sessions)
        rung = rng.choice((0, 0, 1, 1, 2, 3, 4))
        states = lift_states(every, history, R, S)
        logged = [
            random_lift(rng, x, prescribe(x, states[x.lift], day, R, S, False), rung)
            for x in every
            if x.session == key
        ]
        history.append(session(day, *logged, key=key, rung=rung))
    # No load or rep increase, and no follow-up added, from a session at rung 2 or more. (Its
    # weight can fall only by the re-entry rule, which the prescription already applied.)
    for index, found in enumerate(history):
        before = lift_states(every, history[:index], R, S)
        after = lift_states(every, history[: index + 1], R, S)
        for done in found.lifts:
            if done.rung >= 2:
                a, b = before[done.lift], after[done.lift]
                assert b.kg is None or a.kg is None or b.kg <= a.kg
                assert (a.reps, a.extra) == (b.reps, b.extra)
    plans = make_plans(R, S, every, history, day + timedelta(days=1))
    # No prescription above a cap: every goal and cap within the rules file's limit.
    for planned in plans.sessions:
        for item in planned["lifts"]:
            if item["tier"] == 3:
                assert R.tiers[3].sets[0] <= item["sets"] <= R.tiers[3].sets[1]
                continue
            assert item["tier"] in R.tiers_for(item["reps"])
            for branch in item["branches"]:
                limit = R.sets_for(item["reps"], branch["kind"]).limit
                assert branch["goal"] <= branch["cap"] <= limit
                assert branch["cap"] <= branch["goal"] + S.cap_beyond_goal
            assert item["letter"] != "hard"  # the made-up rules aim at the middle letter
    # Never more than 3 planned sessions in 7 days, counting those done.
    done_dates = sorted({date.fromisoformat(h.date) for h in history})
    planned_dates = [date.fromisoformat(p["due"]) for p in plans.sessions]
    every_date = sorted(done_dates[-3:] + planned_dates)
    for d in planned_dates:
        assert sum(1 for x in every_date if d - timedelta(days=6) <= x <= d) <= S.max_sessions_7d
