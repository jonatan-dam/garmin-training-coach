"""D109, office micro-sessions (the M15 amendment): acceptance M1-M13 on made-up data, and the
shared fixture the phone's planner replays in vitest (journal_app/test/fixtures/
strength_micro.json), so the phone and the PC pick the same items and write the same entries.
Nothing here is real, and nothing here is anyone's program (D98)."""

from __future__ import annotations

import copy
import json
import os
import random
from dataclasses import replace
from datetime import date, timedelta

import pandas as pd
import pytest

from coach.config import REPO_ROOT
from coach.features.daily import build_daily_load
from coach.features.sessions import build_session_load
from coach.journal.store import JournalStore
from coach.journal.transform import build_sessions
from coach.phone import snapshot as snap
from coach.recommend import rules as referee_rules
from coach.recommend import texts as referee_texts
from coach.recommend.card import make_plan, resolve
from coach.recommend.settings import RefereeSettings
from coach.strength import micro as mi
from coach.strength.log import (
    log_table,
    micro_from_entries,
    sessions_from_entries,
    validate_answers,
)
from coach.strength.planner import make_plans
from coach.strength.rules_file import (
    MICRO_MAX_ITEMS,
    MICRO_MAX_PRACTICE,
    parse_lifts,
    parse_micro,
    read_lifts,
)
from coach.transform import fit
from tests import micro_data as m
from tests.strength_data import ids_from, logged_week, range_lift, rm_lift, session
from tests.test_features import (
    CONFIG,
    activities,
    activity,
    fit_files,
    mf_sets,
    mf_workouts,
    records,
    typed,
    wellness,
)
from tests.test_referee_rules import answers, facts_for, planner_facts
from tests.test_strength_engine import FOLDER, S, phone_block, rated_rules

SHARED = REPO_ROOT / "journal_app" / "test" / "fixtures" / "strength_micro.json"
AS_OF = date(2026, 11, 30)  # a Monday
DAYS = [  # the PC's dose for the days ahead (made up): a rung-3 day and a day M9 calls none
    {"date": "2026-11-30", "card": True, "none": None, "base": 0, "parts": []},
    {"date": "2026-12-01", "card": False, "none": None, "base": 0, "parts": ["made-up: 0"]},
    {"date": "2026-12-02", "card": False, "none": None, "base": 3, "parts": ["made-up: 3"]},
    {"date": "2026-12-03", "card": False, "none": "Made-up: no strength today.", "base": 0,
     "parts": []},
    {"date": "2026-12-04", "card": False, "none": None, "base": 1, "parts": ["made-up: 1"]},
]  # fmt: skip
WEEK = [(AS_OF + timedelta(days=d)).isoformat() for d in range(8)]  # Monday to the next Monday
CHECK_INS = {
    "none": None,
    "normal": answers(),
    "above_neck": answers(illness="above_neck"),
    "limits": answers(injury_strength="limits"),
    "tired": answers(fatigue=5, soreness=5, stress=5, recovery=0),
    "fever": answers(illness="below_neck_or_fever"),
}


# --- the made-up week ------------------------------------------------------------------------


def lifts_moved():
    return m.moved(read_lifts(FOLDER, rated_rules(), S.tier_limits()).lifts)


def history():
    with ids_from(100):  # the same ids in the shared fixture, whatever tests ran before
        return logged_week(AS_OF - timedelta(days=8))  # X, Y and Z on 22, 24 and 26 Nov


def micro_history():
    """What the PC has seen: three micro-sessions the week before."""
    return [
        m.micro_entry(date(2026, 11, 23), m.ranged("Item Up", 6.0, 12, 12), number=1),
        m.micro_entry(
            date(2026, 11, 24),
            m.ranged("Lift Three", 20.0, 9, 9, kind="move", span=(9, 13)),
            number=2,
        ),
        m.micro_entry(
            date(2026, 11, 25), m.practice("Practice One", "Lift One", 55.0, speed="fast"), number=3
        ),
    ]


VARIANTS = {  # name: (settings changes, micro start)
    "two": ({}, "2026-11-02"),  # four weeks in: two items
    "small": ({}, "2026-11-23"),  # one item until 14 Dec
    "practice": ({}, None),  # practice mode: no start recorded, one item
    "tight": ({"micro_budget_s": 420}, "2026-11-02"),  # the practice gets lighter
    "short": ({"micro_budget_s": 300}, "2026-11-02"),  # the practice does not fit at all
    "tiny": ({"micro_budget_s": 120}, "2026-11-02"),  # nothing fits
}


def block_of(name: str) -> dict:
    changes, start = VARIANTS[name]
    s = replace(S, **changes)
    lifts = lifts_moved()
    done = [m.done(e) for e in micro_history()]
    return phone_block(
        rated_rules(),
        s,
        history(),
        AS_OF,
        lifts=lifts,
        micro_items=m.micro_items(lifts),
        micro=done,
        micro_start=start,
        days=DAYS,
    )


def phone_entries() -> dict[str, list[dict]]:
    """Entries on the phone the PC has not planned from: Monday's micro-session (both moved
    lifts, all their sets) and Tuesday's main session X."""
    monday = m.micro_entry(
        AS_OF,
        m.ranged("Lift Six", 28.0, 13, 13, kind="move", region="lower", span=(13, 17)),
        m.ranged("Lift Three", 20.0, 9, 9, kind="move", span=(9, 13)),
        started="11:40:00",
        saved="11:48:30",
        number=10,
    )
    with ids_from(300):
        tuesday = session(
            AS_OF + timedelta(days=1),
            rm_lift(rm=(4, "easy"), follow=3, target="easy"),
            rm_lift("Lift Two", tier=2, rm=(8, "easy"), follow=3, target="easy"),
        )
    micro = [m.phone_entry(monday)]
    return {"none": [], "micro": micro, "both": [*micro, m.main_phone_entry(tuesday)]}


def plan_cases() -> list[dict]:
    cases = []
    for day in WEEK:
        for check in ("none", "normal"):
            for leg in (None, "yes"):
                for entries in ("none", "both"):
                    cases.append({"block": "two", "day": day, "check": check, "leg": leg,
                                  "entries": entries})  # fmt: skip
    for check in ("above_neck", "limits", "tired", "fever"):
        cases.append(
            {"block": "two", "day": WEEK[0], "check": check, "leg": None, "entries": "none"}
        )
    for day in WEEK[:3]:
        cases.append(
            {"block": "two", "day": day, "check": "normal", "leg": "no", "entries": "micro"}
        )
    for name, days in (
        ("small", (WEEK[0], WEEK[1], "2026-12-14")),
        ("practice", (WEEK[0],)),
        ("tight", (WEEK[0], WEEK[1], WEEK[4])),
        ("short", (WEEK[0], WEEK[1])),
        ("tiny", (WEEK[0],)),
    ):
        for day in days:
            for leg in ("no", "yes"):
                for entries in ("none", "both"):
                    cases.append({"block": name, "day": day, "check": "normal", "leg": leg,
                                  "entries": entries})  # fmt: skip
    return cases


def resolved(case: dict, blocks: dict, entries: dict) -> dict:
    return mi.micro_plan(
        blocks[case["block"]],
        case["day"],
        CHECK_INS[case["check"]],
        case["leg"],
        entries[case["entries"]],
    )


FORMS = {  # the edits the entry cases make (per item of a two-item plan; extra ones are unused)
    "as planned": None,
    "fewer, time up": [
        {"sets": [{"kg": None, "reps": None, "letter": "easy"}]},
        {"skipped": True},
    ],
    "harder, then skipped": [
        {"sets": [{"kg": None, "reps": None, "letter": "middle"}, {"letter": "easy"}]},
        {"skipped": True},
    ],
    "a set past the plan": [
        {"sets": [{"letter": "easy"}, {"letter": "easy"}, {"letter": "easy"}], "speed": "fast"},
        {"sets": [{"letter": "easy"}], "speed": "slow"},
    ],
}


def form_for(plan: dict, name: str) -> list[dict] | None:
    """The named edit on this plan's items: a set's missing kg and reps are the planned ones;
    mobility takes only `skipped`."""
    edits = FORMS[name]
    if edits is None:
        return None
    out = []
    for item, edit in zip(plan["items"], edits, strict=False):
        found = {"skipped": bool(edit.get("skipped"))}
        if item["kind"] != "mobility":
            found["sets"] = [
                {
                    "kg": x.get("kg") if x.get("kg") is not None else item["kg"],
                    "reps": x.get("reps") if x.get("reps") is not None else item["reps"],
                    "letter": x["letter"],
                }
                for x in edit.get("sets", [])
            ]
            found["speed"] = edit.get("speed")
        out.append(found)
    return out


def entry_cases(fixture_cases: list[dict], blocks: dict) -> list[dict]:
    out = []
    picked = [i for i, c in enumerate(fixture_cases) if not c["expected"]["none"]]
    for n, index in enumerate(picked[:: max(1, len(picked) // 12)]):
        case = fixture_cases[index]
        plan = case["expected"]
        for name in FORMS:
            started = None if n % 3 == 2 else f"{case['day']}T11:40:00Z"
            form = form_for(plan, name)
            time_up = name == "fewer, time up"
            leg = case["leg"] or ("no" if n % 2 else None)
            expected = mi.micro_entry_answers(
                blocks[case["block"]], plan, leg, started, form, time_up
            )
            out.append(
                {
                    "case": index,
                    "form_name": name,
                    "leg": leg,
                    "started_at": started,
                    "form": form,
                    "time_up": time_up,
                    "expected": expected,
                }
            )
    return out


@pytest.fixture(scope="module")
def blocks() -> dict:
    return {name: block_of(name) for name in VARIANTS}


@pytest.fixture(scope="module")
def entries() -> dict:
    return phone_entries()


@pytest.fixture(scope="module")
def fixture(blocks, entries) -> dict:
    cases = [{**c, "expected": resolved(c, blocks, entries)} for c in plan_cases()]
    base = blocks["two"]
    for name, block in blocks.items():  # the variants differ in `micro` alone
        assert {k: v for k, v in block.items() if k != "micro"} == {
            k: v for k, v in base.items() if k != "micro"
        }, name
    return {
        "block": {k: v for k, v in base.items() if k != "micro"},
        "micro": {name: block["micro"] for name, block in blocks.items()},
        "check_ins": CHECK_INS,
        "entries": entries,
        "cases": cases,
        "entry_cases": entry_cases(cases, blocks),
    }


def test_shared_fixture_is_current(fixture):
    """The phone's tests read this file. Rewrite it with COACH_WRITE_FIXTURES=1."""

    def line(value) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    text = (
        '{"block":'
        + line(fixture["block"])
        + ',\n"micro":'
        + line(fixture["micro"])
        + ',\n"check_ins":'
        + line(fixture["check_ins"])
        + ',\n"entries":'
        + line(fixture["entries"])
        + ',\n"cases":[\n'
        + ",\n".join(line(case) for case in fixture["cases"])
        + '\n],\n"entry_cases":[\n'
        + ",\n".join(line(case) for case in fixture["entry_cases"])
        + "\n]}\n"
    )
    if os.environ.get("COACH_WRITE_FIXTURES") == "1":
        SHARED.write_text(text, encoding="utf-8")
    assert SHARED.exists(), "run once with COACH_WRITE_FIXTURES=1"
    assert json.loads(SHARED.read_text(encoding="utf-8")) == json.loads(text)


def test_the_fixture_covers_every_branch(fixture):
    """The phone is checked on every way a day can go: none, not today, mobility only, one item
    (start small, practice mode), two items, a practice made lighter, a practice that does not
    fit, the leg question, a moved lift owed and done, a main session logged and due."""
    plans = [c["expected"] for c in fixture["cases"]]
    texts = {p["text"] for p in plans if p["none"]}
    micro_texts = fixture["micro"]["two"]["texts"]
    assert any(t.startswith("No micro-session today") for t in texts)
    assert "Made-up: no strength today." in texts and micro_texts["no_items"] in texts
    assert any(p.get("mobility") for p in plans)
    assert {len(p["items"]) for p in plans} == {0, 1, 2}
    assert any(p.get("ask_leg") for p in plans)
    notes = [n for p in plans for item in p["items"] for n in item["notes"]]
    assert any(n.startswith("lighter") for n in notes)
    kinds = {item["kind"] for p in plans for item in p["items"]}
    assert kinds == {"move", "add", "practice", "mobility"}
    endings = {i["ended"] for c in fixture["entry_cases"] for i in c["expected"]["items"]}
    assert endings == {"done", "harder", "time", "skipped"}


# --- M1: the 10-minute cap --------------------------------------------------------------------

PRACTICE_LIFTS = ("Lift One", "Lift Two", "Lift Four", "Lift Five", "Lift Seven")


def random_micro_csv(rng: random.Random) -> str:
    rows = ["item,kind,lift,region,range_from,range_to,increment_kg,start_kg,sets,minutes"]
    for n in range(rng.randint(0, 5)):
        low = rng.randint(5, 15)
        rows.append(
            f"Add {n},add,,{rng.choice(['upper', 'lower', 'other'])},{low},"
            f"{low + rng.randint(3, 10)},{rng.choice([1, 2, 2.5, 5])},{rng.randint(0, 40)},"
            f"{rng.randint(1, 4)},"
        )
    for lift in rng.sample(PRACTICE_LIFTS, rng.randint(0, 3)):
        rows.append(f"Practice {lift},practice,{lift},,,,,,,")
    for n in range(rng.randint(0, 2)):
        rows.append(
            f"Mobility {n},mobility,,{rng.choice(['upper', 'other'])},,,,,,{rng.randint(1, 10)}"
        )
    return "\n".join(rows) + "\n"


def random_history(rng: random.Random) -> list:
    out = []
    for offset, key in ((0, "X"), (2, "Y"), (4, "Z")):
        found = []
        for item in read_lifts(FOLDER, rated_rules(), S.tier_limits()).lifts:
            if item.session != key:
                continue
            kg = rng.choice([20.0, 42.5, 60.0, 85.0, 117.5, 160.0])
            if item.tier == 3:
                span = (item.range_from, item.range_to)
                found.append(range_lift(item.lift, kg=kg, span=span))
            else:
                found.append(
                    rm_lift(
                        item.lift,
                        tier=item.tier,
                        kg=kg,
                        reps=item.rm_reps,
                        rm=(item.rm_reps, "easy"),
                        target="easy",
                        follow=rng.randint(0, 3),
                    )
                )
        out.append(session(AS_OF - timedelta(days=8 - offset), *found, key=key))
    return out


def variants_of(block: dict, name: str, t: dict, micro: dict) -> list[int]:
    work = mi.sets_seconds([micro["practice_reps"]] * micro["practice_sets"], t)
    return [
        mi.warm_up_seconds(len(x["warmup"]), t) + work
        for x in block["micro_items"]
        if x["item"] == name
    ]


def test_m1_no_plan_goes_over_its_budget_and_a_practice_is_as_heavy_as_fits():
    rng = random.Random(109)
    rules = rated_rules()
    base = read_lifts(FOLDER, rules, S.tier_limits()).lifts
    checked = lighter = 0
    for _ in range(120):
        s = replace(
            S,
            micro_budget_s=rng.choice([120, 240, 300, 420, 600]),
            micro_items=rng.choice([1, 2]),
            micro_start_weeks=0,
            micro_share_pct=rng.randint(30, 90),
            micro_practice_sets=rng.randint(1, 5),
            micro_practice_reps=rng.randint(1, 3),
            micro_moved_sets=rng.randint(1, 4),
            micro_rep_s=rng.randint(2, 5),
            micro_setup_s=rng.randint(10, 40),
            micro_rest_s=rng.randint(20, 90),
            micro_warm_up_s=rng.randint(15, 45),
            micro_change_s=rng.randint(10, 45),
            micro_between_s=rng.randint(10, 60),
        )
        names = tuple(rng.sample(["Lift Three", "Lift Six", "Lift Nine"], rng.randint(0, 3)))
        lifts = m.moved(base, names)
        items = m.micro_items(lifts, random_micro_csv(rng))
        with ids_from(500):
            done = random_history(rng)
        block = phone_block(
            rules, s, done, AS_OF, lifts=lifts, micro_items=items, micro_start=None, days=DAYS
        )
        micro, t = block["micro"], block["micro"]["timing"]
        for day in WEEK:
            check = rng.choice(list(CHECK_INS.values()))
            plan = mi.micro_plan(block, day, check, rng.choice([None, "yes", "no"]), [])
            if plan["none"]:
                continue
            checked += 1
            assert plan["seconds"] == mi.plan_seconds(plan["items"], t) <= t["budget_s"]
            assert len(plan["items"]) <= micro["items_max"]
            practice = [x for x in plan["items"] if x["kind"] == "practice"]
            assert len(practice) <= 1
            if practice:
                found = practice[0]
                others = plan["seconds"] - found["seconds"]
                options = variants_of(block, found["item"], t, micro)
                index = [x["kg"] for x in block["micro_items"] if x["item"] == found["item"]].index(
                    found["kg"]
                )
                # Every heavier weight would overrun the budget beside the other item.
                assert all(others + seconds > t["budget_s"] for seconds in options[:index])
                lighter += index > 0
    assert checked > 200 and lighter > 0


def test_m1_a_practice_that_does_not_fit_gives_way(fixture):
    """If even the empty bar does not fit beside the item chosen first, the practice gives way;
    alone, it takes the heaviest weight that fits."""
    by = {(c["block"], c["day"], c["leg"], c["entries"]): c["expected"] for c in fixture["cases"]
          if c["check"] == "normal"}  # fmt: skip
    t = fixture["micro"]["short"]["timing"]
    beside = by[("short", WEEK[0], "no", "both")]
    assert [x["kind"] for x in beside["items"]] == ["add"]
    work = mi.sets_seconds([2] * 3, t)
    assert beside["seconds"] + t["between_s"] + work > t["budget_s"]  # the bar alone: no warm-up
    alone = by[("short", WEEK[0], "yes", "both")]
    assert [x["kind"] for x in alone["items"]] == ["practice"]
    assert alone["items"][0]["notes"][-1].startswith("lighter")
    tiny = by[("tiny", WEEK[0], "no", "none")]
    assert tiny["none"] and tiny["text"] == fixture["micro"]["tiny"]["texts"]["no_items"]


# --- M2: always easy --------------------------------------------------------------------------


def test_m2_every_set_aims_at_easy_no_rm_and_a_harder_set_ends_its_item(fixture, blocks):
    for case in fixture["cases"]:
        for item in case["expected"]["items"]:
            assert "rm" not in item and "letter" not in item
    for case in fixture["entry_cases"]:
        found = case["expected"]
        assert validate_answers(found) == []
        for item in found["items"]:
            letters = [x["letter"] for x in item["sets"]]
            if case["form_name"] == "as planned":
                assert set(letters) <= {"easy"}
            if "middle" in letters or "hard" in letters:
                assert item["ended"] == "harder" and letters[-1] != "easy"
                assert letters[:-1] == ["easy"] * (len(letters) - 1)  # nothing after it


def test_m2_a_harder_set_holds_the_items_weight_and_reps():
    state = mi.RangeState(6.0, 12, 12, 20, 1.0)
    done = m.done(
        m.micro_entry(AS_OF, m.ranged("Item Up", 6.0, 20, 20, letters=("easy", "middle")))
    )
    mi.apply_range(state, done.items[0], done.date, S, 2)
    assert (state.kg, state.reps, state.change) == (6.0, 12, "hold")


def test_m2_the_easy_range_rule_adds_reps_then_weight():
    state = mi.RangeState(6.0, 12, 12, 20, 1.0)
    day = AS_OF
    for _ in range(S.reps_every_sessions):
        done = m.done(m.micro_entry(day, m.ranged("Item Up", 6.0, 12, 12)))
        mi.apply_range(state, done.items[0], done.date, S, 2)
        day += timedelta(days=1)
    assert state.reps == 13 and state.change == "more_reps"
    top = m.done(m.micro_entry(day, m.ranged("Item Up", 6.0, 20, 20)))
    mi.apply_range(state, top.items[0], top.date, S, 2)
    assert (state.kg, state.reps, state.change) == (7.0, 12, "heavier")


# --- M3: the leg rule -------------------------------------------------------------------------


def test_m3_a_yes_to_the_leg_question_leaves_no_lower_body_item(fixture, blocks):
    for case in fixture["cases"]:
        plan = case["expected"]
        if case["leg"] == "yes":
            assert all(x["region"] != "lower" for x in plan["items"])
            assert not plan.get("ask_leg")
        lower = any(x["region"] == "lower" for x in plan["items"])
        assert plan.get("ask_leg", False) == (case["leg"] is None and lower)
    # The question is the main sessions' own, which names a long or hard run on Garmin's plan.
    assert "Garmin's plan" in blocks["two"]["texts"]["leg_question"]


# --- M4: flagged days -------------------------------------------------------------------------


def test_m4_mobility_only_at_rung_3_or_with_illness_or_injury_and_nothing_on_none_days(fixture):
    by = {(c["block"], c["day"], c["check"], c["leg"], c["entries"]): c["expected"] for c in
          fixture["cases"]}  # fmt: skip
    for check in ("above_neck", "limits", "tired"):
        plan = by[("two", WEEK[0], check, None, "none")]
        assert plan["mobility"] and {x["kind"] for x in plan["items"]} == {"mobility"}
    rung3 = by[("two", "2026-12-02", "normal", None, "none")]  # the PC's base of 3 steps
    assert rung3["rung"] == 3 and {x["kind"] for x in rung3["items"]} == {"mobility"}
    assert "rung 3" in rung3["notes"][0]
    calm = by[("two", WEEK[0], "normal", None, "none")]
    assert not calm["mobility"] and all(x["kind"] != "mobility" for x in calm["items"])
    none_day = by[("two", "2026-12-03", "normal", None, "none")]
    assert none_day["none"] and none_day["text"] == "Made-up: no strength today."
    fever = by[("two", WEEK[0], "fever", None, "none")]
    assert fever["none"] and fever["items"] == []
    saturday = by[("two", "2026-12-05", "normal", None, "none")]
    assert saturday["none"] and saturday["text"].startswith("No micro-session today")


# --- M5: start small --------------------------------------------------------------------------


def test_m5_one_item_until_the_settings_date_then_two(fixture):
    by = {(c["block"], c["day"], c["leg"], c["entries"]): c["expected"] for c in fixture["cases"]
          if c["check"] == "normal"}  # fmt: skip
    small = by[("small", WEEK[0], "no", "none")]
    assert len(small["items"]) == 1 and "until 2026-12-14" in small["notes"][-1]
    later = by[("small", "2026-12-14", "no", "none")]
    assert len(later["items"]) == 2 and not later["notes"]
    two = by[("two", WEEK[0], None, "none")]
    assert len(two["items"]) == 2
    practice = by[("practice", WEEK[0], "no", "none")]  # no start recorded: one item, no date
    assert len(practice["items"]) == 1 and not practice["notes"]
    assert mi.items_max_for({"start_weeks": 0, "start": None, "items_max": 2}, WEEK[0]) == 2


# --- M6: volume -------------------------------------------------------------------------------


def test_m6_a_moved_lift_leaves_its_session_and_its_weekly_sets_go_to_micro_sessions():
    rules = rated_rules()
    lifts = lifts_moved()
    found = make_plans(rules, S, lifts, history(), AS_OF)
    off = make_plans(rules, replace(S, micro_days=()), lifts, history(), AS_OF)
    names = {s["session"]: [x["lift"] for x in s["lifts"]] for s in found.sessions}
    before = {s["session"]: [x["lift"] for x in s["lifts"]] for s in off.sessions}
    assert "Lift Three" not in names["X"] and "Lift Three" in before["X"]
    assert "Lift Six" not in names["Y"] and "Lift Six" in before["Y"]
    planned = {x["lift"]: x.get("sets") for s in off.sessions for x in s["lifts"]}
    block = block_of("two")
    moved = {x["item"]: x for x in block["micro_items"] if x["kind"] == "move"}
    for name in m.MOVED:
        assert moved[name]["weekly"] == planned[name]  # what the main session planned
        assert moved[name]["owed"] == planned[name]  # a new week: nothing done yet
    # Each micro-session does at most the setting's sets of it, until the week's are done.
    plan = mi.micro_plan(block, WEEK[0], answers(), "no", [])
    for item in plan["items"]:
        if item["kind"] == "move":
            assert item["goal"] == min(S.micro_moved_sets, moved[item["item"]]["owed"])
    # Monday's micro-session did both moved lifts' sets: nothing is owed the rest of the week.
    after = phone_entries()["micro"]
    for day in WEEK[1:5]:
        plan = mi.micro_plan(block, day, answers(), "no", after)
        assert all(x["kind"] != "move" for x in plan["items"])
    assert {x["kind"] for x in mi.micro_plan(block, WEEK[7], answers(), "no", after)["items"]} == {
        "move"
    }  # the next Monday: a new week's sets


def test_m6_a_moved_lift_stays_in_its_session_while_micro_sessions_are_off(tmp_path):
    from coach.strength.service import Setup, plan_lifts

    lifts = lifts_moved()
    items = m.micro_items(lifts)
    on = Setup(rated_rules(), lifts, [], [], [], items, [])
    assert plan_lifts(on, S) == (lifts, True)
    for setup, s in (
        (on, replace(S, micro_days=())),  # no weekday set
        (Setup(rated_rules(), lifts, [], [], [], items, ["a problem"]), S),  # micro.csv fails
    ):
        found, active = plan_lifts(setup, s)
        assert not active and not any(x.moved for x in found)
    plain = read_lifts(FOLDER, rated_rules(), S.tier_limits()).lifts
    assert plan_lifts(Setup(rated_rules(), plain, [], [], [], [], []), S)[1] is False  # nothing


def test_m6_a_moved_lift_never_weighed_asks_for_a_weight_under_edit(blocks):
    """A moved lift without a weight (no estimate and no main session that weighed it): the
    card says so, and the first weight entered under Edit becomes its weight."""
    block = copy.deepcopy(blocks["two"])
    for item in block["micro_items"]:
        if item["item"] == "Lift Three":
            item["kg"] = None
    plan = mi.micro_plan(block, WEEK[0], CHECK_INS["normal"], "no", [])
    found = next(x for x in plan["items"] if x["item"] == "Lift Three")
    assert found["kg"] is None
    assert found["notes"][-1] == block["micro"]["texts"]["no_kg"]
    weighed = [x for x in plan["items"] if x["kg"] is not None]
    assert weighed and all(block["micro"]["texts"]["no_kg"] not in x["notes"] for x in weighed)
    entered = m.micro_entry(
        AS_OF + timedelta(days=1),
        m.ranged("Lift Three", 17.5, 11, 11, kind="move", span=(9, 13)),
        number=40,
    )
    state = mi.range_state(None, 9, 13, 2.5, "Lift Three", [m.done(entered)], S, 0)
    assert state.kg == 17.5  # sets within the range: the weight entered stays


def test_m6_added_and_moved_sets_count_in_the_weekly_volume_and_practice_sets_do_not():
    sessions, _issues = load_with(
        [],
        [
            m.micro_entry(
                date(2026, 12, 2),
                m.ranged("Item Up", 6.0, 12, 12),
                m.ranged("Lift Three", 20.0, 9, 9, kind="move", span=(9, 13)),
                started="11:40:00",
                saved="11:49:00",
                number=20,
            ),
            m.micro_entry(
                date(2026, 12, 3),
                m.practice("Practice One", "Lift One", 55.0),
                saved="11:50:00",
                number=21,
            ),
        ],
    )
    s = sessions.set_index("session_id")
    assert s.loc[f"log:{m_id(20)}", "mf_working_sets"] == 4.0
    assert s.loc[f"log:{m_id(20)}", "mf_tonnage_kg"] == 2 * 12 * 6.0 + 2 * 9 * 20.0
    assert s.loc[f"log:{m_id(21)}", "mf_working_sets"] == 0.0  # practice: not working sets
    days = build_daily_load(sessions, DAILY).set_index("date")
    assert days.loc[pd.Timestamp("2026-12-02"), "strength_working_sets"] == 4.0


# --- M7: logging ------------------------------------------------------------------------------


def test_m7_done_as_planned_and_an_edit_make_valid_entries_that_round_trip(fixture, tmp_path):
    made = []
    for n, case in enumerate(fixture["entry_cases"][:8]):
        made.append(
            m.Entry(
                id=m_id(600 + n),
                source="app",
                kind="strength",
                entry_date=fixture["cases"][case["case"]]["day"],
                submitted_at_utc=f"{fixture['cases'][case['case']]['day']}T11:50:00Z",
                utc_offset_min=60,
                questions_version=3,
                answers=case["expected"],
                deleted_at_utc=None,
                seq=n + 1,
                raw_path=None,
            )
        )
    with JournalStore(tmp_path / "journal.sqlite") as journal:
        journal.apply(made, "app", 2)
        back = journal.entries()
    found = micro_from_entries(back)
    assert [x.entry_id for x in found] == sorted(e.id for e in made)
    main, invalid = sessions_from_entries(back)
    assert main == [] and invalid == []  # never a main session, never invalid


def test_m7_there_is_no_migration():
    folder = REPO_ROOT / "journal_app" / "migrations"
    assert sorted(p.name for p in folder.iterdir()) == [
        "0001_init.sql",
        "0002_snapshot.sql",
        "0003_strength.sql",
    ]


# --- M8: no effect on the main lifts ----------------------------------------------------------


def test_m8_the_main_plans_are_equal_with_and_without_micro_entries():
    rng = random.Random(8)
    rules = rated_rules()
    lifts = lifts_moved()
    for _ in range(10):
        with ids_from(700):
            main = random_history(rng)
        main_entries = [m.Entry(**main_entry(x)) for x in main]
        micro = [
            m.micro_entry(
                AS_OF - timedelta(days=rng.randint(1, 9)),
                m.ranged("Item Up", 6.0, 12, 12),
                m.ranged("Lift Three", 20.0, 9, 9, kind="move", span=(9, 13)),
                number=800 + n,
            )
            for n in range(rng.randint(1, 6))
        ]
        alone, _ = sessions_from_entries(main_entries)
        mixed, _ = sessions_from_entries(main_entries + micro)
        assert alone == mixed
        a = make_plans(rules, S, lifts, alone, AS_OF)
        b = make_plans(rules, S, lifts, mixed, AS_OF)
        assert a.sessions == b.sessions and a.states == b.states and a.recent == b.recent
        # D104's 3-in-7 and day-between rules read `recent`: main sessions only.
        assert not set(a.recent) & {e.entry_date for e in micro} - {x.date for x in alone}


# --- M9: rules version 4 and the reviews ------------------------------------------------------


def test_m9_rules_version_4_from_the_first_day_with_the_line_on_micro_days():
    micro = {"micro_from": "2026-11-16", "micro_days": [1, 2, 3, 4, 5]}
    for day, version, line in (
        (date(2026, 11, 13), 3, False),  # the Friday before
        (date(2026, 11, 16), 4, True),  # the first day
        (date(2026, 11, 21), 4, False),  # a Saturday
    ):
        facts = facts_for(day, strength=planner_facts(**micro))
        plan = make_plan(facts, RefereeSettings(race_date=None))
        assert plan["rules_version"] == version == referee_rules.rules_version(facts)
        found = resolve(plan, answers())
        assert (found["strength"].get("micro") == referee_texts.MICRO_LINES[0]) is line
    assert referee_rules.RULES_VERSION == referee_rules.MICRO_FROM == 4
    # The line reads M9's steps alone: a poor-session step does not make the day mobility only.
    facts = facts_for(
        date(2026, 11, 19),
        strength=planner_facts(**micro, poor_steps=3, poor_part="made-up: three poor sessions: 3"),
    )
    found = resolve(make_plan(facts, RefereeSettings(race_date=None)), answers())
    assert found["strength"]["micro"] == referee_texts.MICRO_LINES[0]
    tired = resolve(
        make_plan(facts, RefereeSettings(race_date=None)), answers(illness="above_neck")
    )
    assert tired["strength"]["micro"] == referee_texts.MICRO_LINES[1]


def test_m9_the_reviews_show_micro_sessions_on_their_own_line():
    entries = [
        m.micro_entry(date(2026, 12, 2), m.ranged("Item Up", 6.0, 12, 12),
                      m.practice("Practice One", "Lift One", 55.0, speed="fast"),
                      started="11:40:00", saved="11:48:00", number=30),
        m.micro_entry(date(2026, 12, 3), m.mobility(), number=31),
    ]  # fmt: skip
    table = mi.micro_sessions_table(micro_from_entries(entries), S)
    lines = mi.micro_review_lines(table, None, date(2026, 11, 30), date(2026, 12, 6))
    assert lines == [
        "Micro-sessions (the app's log): 2 on 2 days, 12 minutes (1 timed by the taps, 1 by the "
        "timing model); 2 working sets (added and moved items), 3 practice sets, 1 mobility "
        "only; 0 items ended by a set harder than easy; bar speed: fast 1, as usual 0, slow 0."
    ]
    assert mi.micro_review_lines(table, None, date(2026, 12, 7), date(2026, 12, 13)) == []


# --- M10: limits ------------------------------------------------------------------------------


def test_m10_the_snapshot_with_the_largest_micro_list_stays_inside_the_limits():
    rules = rated_rules()
    every = ("Lift Three", "Lift Six", "Lift Nine")
    lifts = m.moved(read_lifts(FOLDER, rules, S.tier_limits()).lifts, every)
    rows = ["item,kind,lift,region,range_from,range_to,increment_kg,start_kg,sets,minutes"]
    practice = ("Lift One", "Lift Four", "Lift Five", "Lift Seven")[:MICRO_MAX_PRACTICE]
    rows += [f"Practice {x} {'x' * 40},practice,{x},,,,,,," for x in practice]
    rows += [
        f"Item {n} {'y' * 50},add,,upper,10,20,2.5,{n * 10},6,"
        for n in range(MICRO_MAX_ITEMS - len(practice))
    ]
    items = m.micro_items(lifts, "\n".join(rows) + "\n")
    assert len(items) == MICRO_MAX_ITEMS
    done = [m.done(e) for e in micro_history()]
    block = phone_block(
        rules,
        history=history(),
        as_of=AS_OF,
        lifts=lifts,
        micro_items=items,
        micro=done,
        micro_start="2026-11-02",
    )
    assert len(block["micro_items"]) <= snap.MAX_ITEMS
    body = json.dumps(block, ensure_ascii=False)
    assert len(body.encode()) < snap.MAX_BYTES // 2  # the rest of the snapshot fits beside it
    snap._check_limits(block)


def test_m10_too_long_a_micro_list_is_refused():
    lifts = lifts_moved()
    rows = ["item,kind,lift,region,range_from,range_to,increment_kg,start_kg,sets,minutes"]
    rows += [f"Item {n},add,,upper,10,20,1,5,2," for n in range(MICRO_MAX_ITEMS + 1)]
    assert any("at most" in p for p in parse_micro("\n".join(rows) + "\n", lifts).problems)
    rows = rows[:1] + [f"P{n},practice,Lift One,,,,,,," for n in range(MICRO_MAX_PRACTICE + 1)]
    assert any("practice" in p for p in parse_micro("\n".join(rows) + "\n", lifts).problems)


def test_m10_lifts_csv_takes_move_on_tier_3_lifts_only():
    text = (FOLDER / "lifts.csv").read_text(encoding="utf-8")
    header, *rows = text.splitlines()
    marked = [header + ",micro"]
    for row in rows:
        marked.append(row + (",move" if row.startswith(("Lift Three", "Lift One")) else ","))
    found = parse_lifts("\n".join(marked) + "\n", rated_rules(), S.tier_limits())
    assert any("tier-3" in p for p in found.problems)
    good = [r if not r.startswith("Lift One") else r[: -len(",move")] + "," for r in marked]
    found = parse_lifts("\n".join(good) + "\n", rated_rules(), S.tier_limits())
    assert not found.problems
    assert [x.lift for x in found.lifts if x.moved] == ["Lift Three"]


# --- M11-M13: the record ----------------------------------------------------------------------

SWITCH = pd.Timestamp("2026-11-30")
DAILY = wellness("2026-11-20", 20)
# Heart rate for activity 1 at 11:30 (a strength activity) or 17:00 (a run) on 2 Dec.
HEART = pd.concat(
    [
        records(1, "2026-12-02 11:30", list(range(0, 720, 5)), [105] * 144),
        records(1, "2026-12-02 17:00", list(range(0, 2400, 5)), [150] * 480),
    ],
    ignore_index=True,
)


def m_id(number: int) -> str:
    return f"00000000-0000-4000-9000-{number:012d}"


def main_entry(found) -> dict:
    answers = found.as_dict()
    for key in ("entry_id", "date", "submitted_at"):
        answers.pop(key)
    answers["format"] = 1
    return {
        "id": found.entry_id,
        "source": "app",
        "kind": "strength",
        "entry_date": found.date,
        "submitted_at_utc": found.submitted_at,
        "utc_offset_min": 60,
        "questions_version": 3,
        "answers": answers,
        "deleted_at_utc": None,
        "seq": 1,
        "raw_path": None,
    }


def load_with(
    acts: list[dict], micro_entries: list, main=(), recs: pd.DataFrame | None = None
) -> tuple[pd.DataFrame, list[dict]]:
    """session_load from made-up Garmin activities (heart rate from `recs`), main sessions and
    micro-sessions."""
    micro = micro_from_entries(micro_entries)
    frame = activities(*acts)
    return build_session_load(
        frame,
        fit_files(list(frame["activity_id"])),
        recs if recs is not None else typed([], fit.RECORD_COLUMNS),
        DAILY,
        mf_workouts(),
        mf_sets(),
        build_sessions([]),
        CONFIG,
        None,
        None,
        log_table(list(main), micro),
        SWITCH,
        mi.micro_sessions_table(micro, S),
    )


def test_m11_a_micro_entry_alone_is_a_session_with_an_estimate_and_never_flagged():
    entry = m.micro_entry(
        date(2026, 12, 2), m.ranged("Item Up", 6.0, 12, 12), started="11:40:00",
        saved="11:48:00", number=40,
    )  # fmt: skip
    run = activity(1, "running", start="2026-12-02 17:00", minutes=40)
    sessions, issues = load_with([run], [entry], recs=HEART)
    s = sessions.set_index("session_id")
    row = s.loc[f"log:{m_id(40)}"]
    assert row["micro_session"] and row["strength_match"] == "log_only"
    assert pd.isna(row["trimp"]) and row["load_estimate"] == pytest.approx(8 * 0.35)
    assert not any("2026-12-02" in str(i.get("key")) for i in issues)
    days = build_daily_load(sessions, DAILY).set_index("date")
    day = days.loc[pd.Timestamp("2026-12-02")]
    alone, _ = load_with([run], [], recs=HEART)
    without = build_daily_load(alone, DAILY).set_index("date").loc[pd.Timestamp("2026-12-02")]
    assert day["total_trimp"] == without["total_trimp"]  # the day's measured TRIMP
    assert day["total_sessions"] == without["total_sessions"] == 1
    assert day["sessions_without_trimp"] == without["sessions_without_trimp"]
    assert day["strength_sessions"] == 0
    assert day["micro_sessions"] == 1 and day["micro_load_estimate"] == pytest.approx(2.8)
    assert day["run_all_trimp"] == without["run_all_trimp"]  # the running workload (D59)


def test_m12_the_estimate_from_the_taps_capped_or_from_the_timing_model():
    timed = m.micro_entry(date(2026, 12, 2), m.ranged("Item Up", 6.0, 12, 12),
                          started="11:40:00", saved="11:48:00", number=50)  # fmt: skip
    long = m.micro_entry(date(2026, 12, 3), m.ranged("Item Up", 6.0, 12, 12),
                         started="11:30:00", saved="11:45:00", number=51)  # fmt: skip
    model = m.micro_entry(
        date(2026, 12, 4),
        m.ranged("Item Up", 6.0, 12, 12),
        m.practice("Practice One", "Lift One", 55.0),
        saved="11:50:00",
        number=52,
    )
    table = mi.micro_sessions_table(micro_from_entries([timed, long, model]), S).set_index(
        "entry_id"
    )
    assert table.loc[m_id(50), ["minutes", "minutes_source"]].tolist() == [8.0, "log"]
    assert table.loc[m_id(51), ["minutes", "minutes_source"]].tolist() == [10.0, "log"]  # capped
    # Item Up: 2 x 20 s set-up + 24 reps x 3 s + 45 s rest = 157 s. Practice: one warm-up set
    # (30 s + 30 s), 3 x 20 s + 6 reps x 3 s + 2 x 45 s = 228 s. Between the items: 30 s.
    assert table.loc[m_id(52), "minutes_source"] == "model"
    assert table.loc[m_id(52), "minutes"] == pytest.approx((157 + 228 + 30) / 60)
    sessions, _ = load_with([], [timed, long, model])
    estimates = sessions.set_index("log_entry_id")["load_estimate"]
    assert estimates[m_id(50)] == pytest.approx(8 * 0.35)
    assert estimates[m_id(51)] == pytest.approx(10 * 0.35)
    assert estimates[m_id(52)] == pytest.approx((157 + 228 + 30) / 60 * 0.35)


def test_m12_the_estimate_is_its_own_labelled_part_of_the_weekly_load(tmp_path):
    from coach.analysis import views

    entry = m.micro_entry(date(2026, 12, 2), m.ranged("Item Up", 6.0, 12, 12),
                          started="11:40:00", saved="11:48:00", number=55)  # fmt: skip
    run = activity(1, "running", start="2026-12-02 17:00", minutes=40)
    earlier = activity(2, "running", start="2026-11-27 17:00", minutes=40)  # a week before
    sessions, _ = load_with([earlier, run], [entry], recs=HEART)
    daily = build_daily_load(sessions, DAILY)
    tables = views.Tables(frames={"daily_load": daily, "session_load": sessions})
    weekly = views.weekly_summary(tables, pd.Timestamp("2026-12-07"))
    week = weekly[weekly["start"] == pd.Timestamp("2026-11-30")].iloc[0]
    assert week["status"] == "full" and week["micro_load"] == pytest.approx(2.8)
    long = views.weekly_load_long(weekly)
    long = long[long["start"] == pd.Timestamp("2026-11-30")]
    assert long.loc[long["group"] == views.MICRO_GROUP, "trimp"].tolist() == [pytest.approx(2.8)]
    others = long[long["group"] != views.MICRO_GROUP]
    assert others["trimp"].sum() == pytest.approx(week["load"])  # the measured TRIMP alone


def test_m13_a_watch_activity_in_the_window_is_matched_and_counted_once():
    entry = m.micro_entry(
        date(2026, 12, 2), m.ranged("Item Up", 6.0, 12, 12), started="11:40:00",
        saved="11:48:00", number=60,
    )  # fmt: skip
    inside = activity(1, "strength_training", start="2026-12-02 11:30", minutes=12)
    sessions, issues = load_with([inside], [entry], recs=HEART)
    s = sessions.set_index("session_id")
    assert f"log:{m_id(60)}" not in s.index  # one session: the watch's
    row = s.loc["garmin:1"]
    assert row["micro_session"] and row["strength_match"] == "matched"
    assert row["log_entry_id"] == m_id(60) and row["mf_working_sets"] == 2.0
    assert pd.notna(row["trimp"]) and row["load_estimate"] == pytest.approx(2.8)
    assert not any(i["check"] == "garmin_only_strength" for i in issues)
    day = build_daily_load(sessions, DAILY).set_index("date").loc[pd.Timestamp("2026-12-02")]
    assert day["micro_load_estimate"] == 0.0  # measured: the estimate is not added
    assert day["strength_trimp"] == pytest.approx(row["trimp"])


def test_m13_an_activity_outside_the_window_stays_a_session_of_its_own():
    entry = m.micro_entry(
        date(2026, 12, 2), m.ranged("Item Up", 6.0, 12, 12), started="11:40:00",
        saved="11:48:00", number=61,
    )  # fmt: skip
    outside = activity(1, "strength_training", start="2026-12-02 12:10", minutes=30)
    sessions, issues = load_with([outside], [entry])
    s = sessions.set_index("session_id")
    assert s.loc[f"log:{m_id(61)}", "strength_match"] == "log_only"
    assert s.loc["garmin:1", "strength_match"] == "garmin_only"
    assert not s.loc["garmin:1", "micro_session"]


def test_m13_a_main_session_and_a_micro_session_on_one_date_are_not_several_workouts():
    entry = m.micro_entry(
        date(2026, 12, 2), m.ranged("Item Up", 6.0, 12, 12), started="11:40:00",
        saved="11:48:00", number=62,
    )  # fmt: skip
    with ids_from(900):
        main = replace(
            session(date(2026, 12, 2), rm_lift(rm=(4, "easy"), follow=2)),
            started_at="2026-12-02T17:00:00Z",
        )
    acts = [
        activity(1, "strength_training", start="2026-12-02 11:35", minutes=12),
        activity(2, "strength_training", start="2026-12-02 17:05", minutes=50),
    ]
    sessions, issues = load_with(acts, [entry], main=[main])
    s = sessions.set_index("session_id")
    assert s.loc["garmin:1", "log_entry_id"] == m_id(62) and s.loc["garmin:1", "micro_session"]
    assert s.loc["garmin:2", "log_entry_id"] == main.entry_id
    assert not s.loc["garmin:2", "micro_session"]
    assert not any(i["key"] == "2026-12-02" for i in issues)


def test_m13_the_review_compares_the_estimate_with_the_measurement():
    entry = m.micro_entry(
        date(2026, 12, 2), m.ranged("Item Up", 6.0, 12, 12), started="11:40:00",
        saved="11:48:00", number=63,
    )  # fmt: skip
    inside = activity(1, "strength_training", start="2026-12-02 11:30", minutes=12)
    sessions, _ = load_with([inside], [entry], recs=HEART)
    table = mi.micro_sessions_table(micro_from_entries([entry]), S)
    lines = mi.micro_review_lines(table, sessions, date(2026, 11, 30), date(2026, 12, 6))
    trimp = sessions.set_index("session_id").loc["garmin:1", "trimp"]
    assert lines[-1] == (
        f"Micro-sessions with a watch activity: 1; estimated load 2.8 against measured TRIMP "
        f"{trimp:.1f} ([load] micro_load_per_min sets the estimate)."
    )


def test_the_micro_list_checks_its_rows():
    lifts = lifts_moved()
    text = (
        "item,kind,lift,region,range_from,range_to,increment_kg,start_kg,sets,minutes\n"
        "A,add,,upper,,,1,5,2,\n"  # no range
        "B,practice,Lift Three,,,,,,,\n"  # a tier-3 lift
        "C,practice,Lift Eight,,,,,,,\n"  # a bodyweight lift
        "D,mobility,,upper,,,,,,11\n"  # too long
        "E,stretch,,upper,,,,,,5\n"  # an unknown kind
        "F,add,,upper,10,20,1,5,2,\n"
        "F,add,,upper,10,20,1,5,2,\n"  # listed twice
    )
    problems = parse_micro(text, lifts).problems
    assert len(problems) == 6, problems
    assert parse_micro(None, lifts).items == [] and parse_micro(None, lifts).problems == []
    assert not parse_micro(m.MICRO_CSV, lifts).problems


def test_the_payloads_are_independent_copies(fixture):
    """The fixture's entries are not changed by planning (the phone keeps its queue as is)."""
    before = copy.deepcopy(fixture["entries"])
    block = {**fixture["block"], "micro": fixture["micro"]["two"]}
    mi.micro_plan(block, WEEK[1], answers(), None, fixture["entries"]["both"])
    assert fixture["entries"] == before


def test_m9_the_referee_review_reads_the_log_from_the_switch_and_micro_sessions_apart():
    """The user's answer (2026-12-05): from the switch, `coach referee review` reads the weekly
    sets from the app's log, main sessions only; micro-sessions get their own line (D109)."""
    from coach.analysis.views import Tables
    from coach.recommend import reports
    from coach.recommend.texts import date_text

    with ids_from(950):
        main = [
            session(
                date(2026, 12, 1), rm_lift(rm=(4, "easy"), follow=3), range_lift(reps=(13, 11))
            ),
            session(date(2026, 12, 3), rm_lift("Lift Two", tier=2, rm=(8, "easy"), follow=2)),
        ]
    micro = micro_from_entries(
        [m.micro_entry(date(2026, 12, 2), m.ranged("Item Up", 6.0, 12, 12), number=70)]
    )
    tables = Tables(
        frames={
            "strength_log": log_table(main, micro),
            "micro_sessions": mi.micro_sessions_table(micro, S),
        }
    )
    lines = reports._sets(tables, date(2026, 11, 23), date(2026, 12, 6), date(2026, 11, 30))
    assert lines[0] == "Sets done (MacroFactor): no export covers this period."
    week = date_text(date(2026, 11, 30))
    # Lift One 4 sets, Lift Three 2, Lift Two 3: 9 sets, a median of 3 per lift per session.
    assert lines[1] == f"Sets done (the app's log), by week: {week} 9 sets, 3 per lift."
    assert lines[2].startswith("Micro-sessions (the app's log): 1 on 1 days")
    assert reports.log_sets_by_week(tables) == {date(2026, 11, 30): (9.0, 3.0)}
    before = reports._sets(tables, date(2026, 11, 23), date(2026, 12, 6))  # no switch yet
    assert before[0] == "Sets done (MacroFactor): no export covers this period."
    assert not any("the app's log), by week" in line for line in before)
