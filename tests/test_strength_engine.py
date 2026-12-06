"""M15 acceptance 5: the session engine on the made-up rules: every branch, the stops at the
letter and at the cap, the three taps, slipping, too hard and pain, the rest, the rungs. The
same made-up sessions, entry by entry, are written to a shared fixture that the phone's engine
(journal_app/public/strength.js) replays in vitest, so the two stay equal (D102).

With the made-up rules (tests/fixtures/strength) at RM 4 in a tier-1 slot: after the easy letter
"twos" (2 reps, goal 3, at most 4), after middle or hard "ones" (goal 4, at most 5), stops from
the RM's target letter. At RM 8 in a tier-2 slot: after easy "most sets" (6 reps, goal 3, at
most 4), after middle or hard "part sets" (3 reps, goal 5, at most 6), stops from the RM's own
letter. The lowest stop letter is middle. Nothing here is real.
"""

from __future__ import annotations

import json
import os
from datetime import date

import pytest

from coach.config import REPO_ROOT
from coach.recommend.card import make_plan
from coach.recommend.settings import RefereeSettings
from coach.strength.dose import CONSTANT_KEYS
from coach.strength.engine import entry_lifts, for_day, run, tier3_sets
from coach.strength.log import validate_answers
from coach.strength.micro import micro_block
from coach.strength.planner import make_plans
from coach.strength.rules_file import check_files, folder_files, read_lifts
from coach.strength.service import plan_output, snapshot_block
from coach.strength.settings import StrengthConfig, StrengthSettings
from tests.strength_data import FIXTURE as FOLDER
from tests.strength_data import S
from tests.test_referee_rules import facts_for

SHARED = REPO_ROOT / "journal_app" / "test" / "fixtures" / "strength.json"
DAY = date(2026, 12, 1)


def rated_rules():
    """The made-up rules with no easy-letter first sessions, so the RMs aim at middle."""
    files = folder_files(FOLDER)
    files["rules.toml"] = files["rules.toml"].replace("first_sessions = 3", "first_sessions = 0")
    check = check_files(files)
    assert check.ok, check.problems
    return check.rules


def phone_block(
    rules=None,
    s: StrengthSettings = S,
    history=(),
    as_of: date = DAY,
    *,
    lifts=None,
    micro_items=None,
    micro=(),
    micro_start: str | None = None,
    days: list[dict] | None = None,
) -> dict:
    """The snapshot's strength block on the made-up folder; with `micro_items` (a list, maybe
    empty), its office micro-sessions too (D109)."""
    rules = rules or rated_rules()
    found = lifts if lifts is not None else read_lifts(FOLDER, rules, s.tier_limits()).lifts
    plans = make_plans(rules, s, found, list(history), as_of)
    strength = make_plan(facts_for(as_of), RefereeSettings(race_date=None))["strength"]
    constants = {key: strength[key] for key in CONSTANT_KEYS}
    days = days or [{"date": as_of.isoformat(), "card": True, "none": None, "base": 0, "parts": []}]
    config = StrengthConfig(mode="practice", settings=s)
    block_micro = None
    if micro_items is not None:
        block_micro = micro_block(
            rules, s, found, micro_items, plans, list(history), list(micro), as_of, micro_start
        )
    output = plan_output(plans, block_micro)
    return snapshot_block(
        rules, config, output, constants, days, "made-up", f"{as_of}T07:00:00+01:00"
    )


BLOCK = phone_block()
CONTEXT = BLOCK["context"]


def session_of(key: str, rung: int, steps: int | None = None, block: dict = BLOCK) -> dict:
    found = next(s for s in block["sessions"] if s["session"] == key)
    lifts = for_day([block["lifts"][i] for i in found["lifts"]], found["due"])
    return {
        "session": key,
        "lifts": lifts,
        "dose": {"rung": rung, "steps": rung if steps is None else steps},
    }


def rm(reps, letter, **extra):
    return {"type": "rm", "reps": reps, "letter": letter, **extra}


def follow(letter="easy", reps=1, **extra):
    return {"type": "set", "reps": reps, "letter": letter, **extra}


LEG_NO = {"type": "leg", "answer": "no"}
WARM = {"type": "warm_up", "feel": "usual"}


def lift(state, index=0):
    return state["lifts"][index]


# --- the cases, shared with the phone ---------------------------------------------------------

CASES = {
    # tier 1, RM 4 at middle: "ones", goal 4, at most 5; easy follow-ups run to the cap
    "middle to the cap": ("X", 0, [LEG_NO, WARM, rm(4, "middle"), *[follow()] * 5]),
    # the easy letter: "twos"; the stop letter is middle (the target's)
    "easy, stop letter": (
        "X",
        0,
        [LEG_NO, WARM, rm(4, "easy"), follow(reps=2), follow("middle", 2)],
    ),
    # harder than the target: the hard row, rest at the top
    "hard, longer rest": ("X", 0, [LEG_NO, WARM, rm(4, "hard"), follow(), follow("hard")]),
    # missed: the reps reached (3) pick the row, up to its goal of 3, never extended
    "missed": ("X", 0, [LEG_NO, WARM, rm(3, "middle"), *[follow()] * 4]),
    "no reps": ("X", 0, [LEG_NO, WARM, rm(0, "hard")]),
    "draining": ("X", 0, [LEG_NO, WARM, rm(4, "middle", draining=True), follow()]),
    "form broke": ("X", 0, [LEG_NO, WARM, rm(4, "middle", form=True), follow()]),
    "four left": ("X", 0, [LEG_NO, WARM, rm(4, "easy", left4=True), follow(reps=2)]),
    "four left needs easy": ("X", 0, [LEG_NO, WARM, rm(4, "middle", left4=True)]),
    # tier 2: stops from the RM's own letter
    "tier 2 middle": (
        "X",
        0,
        [
            LEG_NO,
            WARM,
            rm(4, "middle"),
            *[follow()] * 5,
            WARM,
            rm(8, "middle"),
            *[follow(reps=3)] * 6,
        ],
    ),
    "tier 2 easy": (
        "X",
        0,
        [
            LEG_NO,
            WARM,
            rm(4, "middle"),
            *[follow()] * 5,
            WARM,
            rm(8, "easy"),
            follow(reps=6),
            follow("middle", 6),
        ],
    ),
    # too hard, three times then a fourth: the made-up order: fewer reps, longer rest, lighter
    "too hard": (
        "X",
        0,
        [
            LEG_NO,
            WARM,
            rm(4, "middle"),
            {"type": "skip"},
            WARM,
            rm(8, "middle"),
            *[follow(reps=3, too_hard=True)] * 4,
        ],
    ),
    "slipping past the goal": (
        "X",
        0,
        [LEG_NO, WARM, rm(4, "middle"), *[follow()] * 3, follow(slipping=True)],
    ),
    "rest past the goal": (
        "X",
        0,
        [LEG_NO, WARM, rm(4, "middle"), *[follow(rest_s=120)] * 3, follow(rest_s=151), follow()],
    ),
    "pain": ("X", 0, [LEG_NO, WARM, rm(4, "middle"), follow(), {"type": "pain"}, WARM]),
    "skip": ("X", 0, [LEG_NO, {"type": "skip"}, WARM]),
    "rung 1": ("X", 1, [LEG_NO, WARM, rm(4, "middle"), follow(), follow("middle")]),
    "rung 2": ("X", 2, [LEG_NO, WARM, rm(4, "middle"), *[follow()] * 5]),
    "rung 3": ("X", 3, [LEG_NO, WARM, follow(), follow("middle")]),
    "rung 4": ("X", 4, [LEG_NO, WARM, follow()]),
    "leg yes": ("X", 1, [{"type": "leg", "answer": "yes"}, WARM, follow(), WARM, rm(8, "middle")]),
    "heavy warm-up": (
        "X",
        1,
        [LEG_NO, {"type": "warm_up", "feel": "heavy"}, rm(4, "middle"), *[follow()] * 5],
    ),
    "tier 3": (
        "X",
        0,
        [
            LEG_NO,
            WARM,
            rm(4, "middle"),
            *[follow()] * 5,
            WARM,
            rm(8, "middle"),
            *[follow(reps=3)] * 6,
            follow(reps=14),
            follow(reps=8),
        ],
    ),
    "tier 3 too hard at rung 1": (
        "X",
        1,
        [LEG_NO, WARM, {"type": "skip"}, WARM, {"type": "skip"}, follow("hard", 10)],
    ),
    "extra after the stop": (
        "X",
        0,
        [
            LEG_NO,
            WARM,
            rm(4, "middle"),
            *[follow()] * 5,
            {"type": "extra", "lift": 0, "reps": 1, "letter": "middle"},
        ],
    ),
    "end": (
        "X",
        0,
        [
            LEG_NO,
            WARM,
            rm(4, "middle"),
            follow(),
            {"type": "end"},
            {"type": "extra", "lift": 0, "reps": 1, "letter": "hard"},
        ],
    ),
    "no estimate": (
        "Z",
        0,
        [
            LEG_NO,
            WARM,
            rm(4, "middle"),
            *[follow()] * 5,
            WARM,
            rm(8, "middle"),
            *[follow(reps=3)] * 6,
            follow(reps=10, kg=12),
            follow(reps=9),
        ],
    ),
    # the weight used: entered on the RM and on a follow-up, the next sets continue from it
    "a different weight": (
        "X",
        0,
        [LEG_NO, WARM, rm(4, "middle", kg=85), follow(), follow(kg=82.5), *[follow()] * 3],
    ),
    # a tier-3 set at another weight than planned; over the range, the next set is heavier
    "tier 3 at another weight": (
        "X",
        0,
        [
            LEG_NO,
            WARM,
            {"type": "skip"},
            WARM,
            {"type": "skip"},
            follow(reps=10, kg=30),
            follow(reps=14),
        ],
    ),
    "ignored entries": (
        "X",
        0,
        [
            WARM,
            rm(4, "middle"),
            LEG_NO,
            rm(4, "middle"),
            WARM,
            rm(4, "moderate"),
            rm(4, "middle"),
            follow(letter="x"),
        ],
    ),
}


def run_case(name: str) -> tuple[dict, list[dict]]:
    key, rung, events = CASES[name]
    session = session_of(key, rung)
    steps = [run(session, CONTEXT, events[:n])["next"] for n in range(len(events) + 1)]
    return run(session, CONTEXT, events), steps


def test_middle_runs_to_the_cap():
    state, steps = run_case("middle to the cap")
    one = lift(state)
    assert steps[0] == {"type": "leg"}
    assert steps[1]["type"] == "warm_up" and steps[1]["sets"][-1] == [62.5, 2]
    assert steps[2] == {
        "type": "rm",
        "lift": 0,
        "rung": 0,
        "kg": 80.0,
        "reps": 4,
        "letter": "middle",
        "rest": [200, 260],
    }
    assert steps[3] | {} == {
        "type": "follow",
        "lift": 0,
        "rung": 0,
        "number": 1,
        "goal": 4,
        "cap": 5,
        "kg": 80.0,
        "reps": 1,
        "label": "ones",
        "stop": "middle",
        "rest": [100, 150],
    }
    assert one["status"] == "done" and one["stop_text"] == "stop: at the cap, 5 follow-ups"
    assert steps[-1]["type"] == "warm_up" and steps[-1]["lift"] == 1


def test_the_easy_letter_and_its_stop():
    one = lift(run_case("easy, stop letter")[0])
    assert (one["kind"], one["follow_reps"], one["goal"], one["cap"]) == ("twos", 2, 3, 4)
    assert one["stop_text"] == "stop: the stop letter reached, 2 follow-ups"


def test_harder_takes_the_hard_row_with_the_longest_rest():
    state, steps = run_case("hard, longer rest")
    assert steps[3]["rest"] == [150, 150] and lift(state)["harder"]
    assert lift(state)["cap"] == lift(state)["goal"] == 4  # harder: nothing beyond the goal
    assert lift(state)["stop_text"] == "stop: the stop letter reached, 2 follow-ups"


def test_a_missed_rm_sizes_the_follow_ups_for_the_reps_reached():
    one = lift(run_case("missed")[0])
    # the made-up "ones" at RM 3: goal 3, and never extended
    assert (one["kind"], one["goal"], one["cap"]) == ("ones", 3, 3)
    assert one["stop_text"] == "stop: at the cap, 3 follow-ups"
    assert lift(run_case("no reps")[0])["stop_text"] == "no reps on the RM: no follow-ups"


def test_the_three_taps():
    drained = run_case("draining")
    assert drained[1][3]["rest"] == [150, 150]  # draining counts as harder
    assert lift(drained[0])["sets"][0]["draining"] is True
    broke = lift(run_case("form broke")[0])
    assert broke["sets"][0]["form"] is True and broke["harder"]
    assert lift(run_case("four left")[0])["sets"][0]["left4"] is True
    assert "left4" not in lift(run_case("four left needs easy")[0])["sets"][0]


def test_tier_two_stops_from_its_own_letter():
    two = lift(run_case("tier 2 middle")[0], 1)
    assert (two["kind"], two["follow_reps"], two["goal"], two["cap"]) == ("part", 3, 5, 6)
    assert two["stop_text"] == "stop: at the cap, 6 follow-ups"
    easy = lift(run_case("tier 2 easy")[0], 1)
    assert (easy["kind"], easy["follow_reps"], easy["goal"], easy["cap"]) == ("most", 6, 3, 4)
    assert easy["stop_text"] == "stop: the stop letter reached, 2 follow-ups"


def test_too_hard_follows_the_rules_files_order_then_stops():
    state, steps = run_case("too hard")
    assert steps[6]["reps"] == 3 and steps[7]["reps"] == 2  # the made-up order: one rep fewer
    assert steps[8]["rest"] == [155, 155]  # then longer rest: 110 + 45
    assert steps[9]["kg"] == 47.5  # then lighter
    assert lift(state, 1)["stop_text"] == "stop: still too hard after the changes, 4 follow-ups"


def test_slipping_and_the_rest_past_the_goal():
    assert lift(run_case("slipping past the goal")[0])["stop_text"] == (
        "stop: technique slipping past the goal, 4 follow-ups"
    )
    one = lift(run_case("rest past the goal")[0])
    assert one["stop_text"] == "stop: past the goal the rest went beyond the tier's, 4 follow-ups"


def test_pain_ends_the_lift_and_skip_moves_on():
    state, steps = run_case("pain")
    assert lift(state)["status"] == "pain" and steps[-2]["lift"] == 1
    assert lift(run_case("skip")[0])["status"] == "skipped"


def test_the_rungs():
    one = lift(run_case("rung 1")[0])
    assert one["stop"] == "middle" and one["stop_text"].startswith("stop: the stop letter")
    two = lift(run_case("rung 2")[0])
    assert two["cap"] == two["goal"] == 4 and two["stop_text"] == "stop: at the cap, 4 follow-ups"
    state, steps = run_case("rung 3")
    three = lift(state)
    assert steps[2]["type"] == "follow"  # no RM
    assert (three["goal"], three["cap"], three["allowed"]) == (2, 2, "easy")
    assert three["sets"][1]["past"] is True  # middle is harder than rung 3 allows
    four = lift(run_case("rung 4")[0])
    assert (four["goal"], four["cap"], four["status"]) == (1, 1, "done")
    assert [tier3_sets(2, r) for r in range(5)] == [2, 2, 1, 1, 1]
    assert [tier3_sets(5, r) for r in range(5)] == [5, 5, 4, 2, 1]


def test_the_leg_question_and_a_heavy_warm_up():
    state, steps = run_case("leg yes")
    assert lift(state)["rung"] == 4 and lift(state)["cap"] == 1  # lower body: the floor
    assert lift(state, 1)["rung"] == 1  # upper body: the session's rung
    heavy = lift(run_case("heavy warm-up")[0])
    assert heavy["rung"] == 2 and heavy["cap"] == heavy["goal"] == 4


def test_tier_three_range_sets():
    state, steps = run_case("tier 3")
    three = lift(state, 2)
    assert three["sets"][0]["kg"] == 20.0 and three["sets"][1]["kg"] == 21.0  # 14 > 13: heavier
    assert three["status"] == "done" and three["stop_text"] == "done: 2 sets"
    late = lift(run_case("tier 3 too hard at rung 1")[0], 2)
    assert late["sets"][0]["past"] is True and late["stop_text"].startswith("stop: harder than")


def test_extra_sets_and_the_end():
    one = lift(run_case("extra after the stop")[0])
    assert [s["kind"] for s in one["sets"]][-1] == "extra"
    state, steps = run_case("end")
    assert state["ended"] and steps[-1] == {"type": "done"}
    assert [x["status"] for x in state["lifts"]] == ["session_end"] * 3
    assert lift(state)["sets"][-1]["kind"] == "extra"


def test_without_an_estimate_the_entered_weight_is_used():
    state, steps = run_case("no estimate")
    nine = lift(state, 2)
    assert steps[-3]["kg"] is None
    assert nine["sets"][0]["kg"] == 12.0 and nine["sets"][1]["kg"] == 12.0


def test_entries_out_of_place_are_ignored():
    state, _ = run_case("ignored entries")
    assert [s["kind"] for s in lift(state)["sets"]] == ["rm"]


@pytest.mark.parametrize("name", list(CASES))
def test_every_case_makes_a_valid_entry(name):
    key, rung, _events = CASES[name]
    state, _ = run_case(name)
    answers = {
        "format": 1,
        "plan": "made-up",
        "session": key,
        "mode": "live",
        "rung": rung,
        "steps": rung,
        "parts": [],
        "leg": "no",
        "lifts": entry_lifts(state, session_of(key, rung)["lifts"]),
    }
    assert validate_answers(answers) == []


def test_reentry_variants_by_the_phones_date():
    lifts = [BLOCK["lifts"][0]]
    assert for_day(lifts, "2026-12-01")[0]["kg"] == 80.0
    late = dict(
        lifts[0],
        gap_easy_from="2026-12-10",
        gap_lighter_from="2026-12-20",
        lighter_kg=77.5,
        lighter_warmup=[[20.0, 6]],
    )
    assert for_day([late], "2026-12-11")[0]["letter"] == "easy"
    assert for_day([late], "2026-12-11")[0]["kg"] == 80.0
    lighter = for_day([late], "2026-12-20")[0]
    assert (lighter["kg"], lighter["warmup"], lighter["letter"]) == (77.5, [[20.0, 6]], "easy")


def test_run_does_not_change_its_inputs():
    session = session_of("X", 0)
    before = json.dumps(session, sort_keys=True)
    run(session, CONTEXT, CASES["too hard"][2])
    assert json.dumps(session, sort_keys=True) == before


def test_the_weight_used_replaces_the_planned_one():
    state, steps = run_case("a different weight")
    one = lift(state)
    assert [s["kg"] for s in one["sets"]] == [85.0, 85.0, 82.5, 82.5, 82.5, 82.5]
    assert steps[3]["type"] == "follow" and steps[3]["kg"] == 85.0  # after the RM at 85
    assert steps[5]["kg"] == 82.5 and one["status"] == "done"


def test_a_tier_3_set_at_another_weight():
    state, steps = run_case("tier 3 at another weight")
    three = lift(state, 2)
    assert steps[5]["type"] == "range" and steps[5]["kg"] == 20.0  # as planned
    assert [(s["kg"], s["reps"]) for s in three["sets"]] == [(30.0, 10), (30.0, 14)]
    assert three["kg"] == 31.0 and three["status"] == "done"  # 14 is over 13: one step up


def test_a_negative_or_boolean_weight_is_ignored():
    session = session_of("X", 0)
    for kg in (-5, True):
        state = run(session, CONTEXT, [LEG_NO, WARM, rm(4, "middle", kg=kg)])
        assert lift(state)["sets"][0]["kg"] == 80.0


# --- the shared fixture -----------------------------------------------------------------------


def build_fixture() -> dict:
    sessions = {}
    cases = []
    for name, (key, rung, events) in CASES.items():
        ref = f"{key}{rung}"
        sessions.setdefault(ref, session_of(key, rung))
        state, steps = run_case(name)
        cases.append(
            {"name": name, "session": ref, "events": events, "steps": steps, "final": state}
        )
    return {"context": CONTEXT, "sessions": sessions, "cases": cases}


def test_shared_fixture_is_current():
    """The phone's tests read this file. Rewrite it with COACH_WRITE_FIXTURES=1."""
    fixture = build_fixture()

    def line(value) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    text = (
        '{"context":'
        + line(fixture["context"])
        + ',\n"sessions":{\n'
        + ",\n".join(f"{json.dumps(k)}:{line(v)}" for k, v in fixture["sessions"].items())
        + '\n},"cases":[\n'
        + ",\n".join(line(case) for case in fixture["cases"])
        + "\n]}\n"
    )
    if os.environ.get("COACH_WRITE_FIXTURES") == "1":
        SHARED.write_text(text, encoding="utf-8")
    assert SHARED.exists(), "run once with COACH_WRITE_FIXTURES=1"
    assert json.loads(SHARED.read_text(encoding="utf-8")) == fixture
