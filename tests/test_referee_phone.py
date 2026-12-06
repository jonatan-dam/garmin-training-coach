"""M9 (D63): the phone resolves the PC's card with its own check-in in JavaScript
(journal_app/public/referee.js). This writes the shared fixture its vitest checks against:
plans, check-in combinations and Python's resolution of each, so the phone's pick stays equal
to Python's. Nothing here is real: the plans come from made-up facts and the made-up athlete."""

from __future__ import annotations

import itertools
import json
import os
import re
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from coach.analysis import views
from coach.config import REPO_ROOT, Settings
from coach.phone import snapshot as snap
from coach.recommend import texts
from coach.recommend.card import OUTCOMES, make_plan, resolve
from coach.recommend.facts import gather_facts
from coach.recommend.settings import RefereeSettings
from tests.dashboard_data import write_processed
from tests.test_referee_rules import answers, facts_for, planner_facts, span

FIXTURE = REPO_ROOT / "journal_app" / "test" / "fixtures" / "referee.json"
REFEREE_JS = REPO_ROOT / "journal_app" / "public" / "referee.js"
WORKER_SNAPSHOT_JS = REPO_ROOT / "journal_app" / "src" / "snapshot.js"
TODAY = date(2026, 11, 4)


def plans(tmp_path) -> list[dict]:
    settings = Settings(data_dir=tmp_path / "TrainingData", db_dir=tmp_path / "local")
    write_processed(settings, pd.Timestamp(TODAY))
    tables = views.load_tables(settings.processed_dir)
    made = datetime(2026, 11, 4, 7, 12, tzinfo=timezone(timedelta(hours=1)))
    thursday = date(2026, 11, 19)
    return [
        # The made-up athlete's card for 4 Nov: a few causes fire.
        make_plan(gather_facts(tables, TODAY, made), RefereeSettings()),
        # Build phase, a hard stretch, and a fever earlier this week: easy all week.
        make_plan(
            facts_for(
                thursday,
                phase={"phase": "build", "since": "2026-11-02"},
                illness={3: "below_neck_or_fever"},
                check_in=span(1, 4, 1),
            ),
            RefereeSettings(race_date=None),
        ),
        # Race week: no strength, whatever the check-in.
        make_plan(facts_for(date(2026, 11, 17)), RefereeSettings(race_date="2026-11-20")),
        # Rules version 3 (M15, D106): the planner's session B, nothing else in the way.
        make_plan(facts_for(thursday, strength=planner_facts()), RefereeSettings(race_date=None)),
        # In the build phase after two poor sessions (the planner's own step), other rung starts.
        make_plan(
            facts_for(
                thursday,
                phase={"phase": "build", "since": "2026-11-02"},
                strength=planner_facts(
                    poor_steps=1,
                    poor_part="made-up: two poor sessions: 1",
                    rung_starts=[2, 4, 6, 8],
                ),
            ),
            RefereeSettings(race_date=None),
        ),
        # The day after the last session: the floor.
        make_plan(
            facts_for(thursday, strength=planner_facts(session_dates=["2026-11-16", "2026-11-18"])),
            RefereeSettings(race_date=None),
        ),
        # Race week under the planner: no strength, and no rung.
        make_plan(
            facts_for(date(2026, 11, 17), strength=planner_facts()),
            RefereeSettings(race_date="2026-11-20"),
        ),
        # Rules version 4 (D109): micro-sessions offered on working days from 16 Nov. A Thursday
        # after two poor sessions: the micro line reads M9's steps alone, without that step.
        make_plan(
            facts_for(thursday, strength=planner_facts(**MICRO, **POOR)),
            RefereeSettings(race_date=None),
        ),
        # The Saturday after: rules version 4, but no micro-session that day.
        make_plan(
            facts_for(date(2026, 11, 21), strength=planner_facts(**MICRO)),
            RefereeSettings(race_date=None),
        ),
    ]


MICRO = {"micro_from": "2026-11-16", "micro_days": [1, 2, 3, 4, 5]}
POOR = {"poor_steps": 1, "poor_part": "made-up: two poor sessions: 1"}
FULL_LISTS = (0, 3, 7)  # the plans checked against every check-in combination


def check_ins() -> list[dict | None]:
    found: list[dict | None] = [None, {}]
    for illness, running, strength in itertools.product(
        ("none", "above_neck", "below_neck_or_fever"),
        ("none", "niggle", "limits", "prevents"),
        ("none", "niggle", "limits", "prevents"),
    ):
        if running in ("none", "limits") or strength in ("none", "limits"):
            found.append(answers(illness=illness, injury_running=running, injury_strength=strength))
    for scale, at, short in (
        ("recovery", 3, 4),
        ("sleep_quality", 2, 3),
        ("fatigue", 4, 3),
        ("soreness", 4, 3),
        ("stress", 4, 3),
    ):
        found.append(answers(**{scale: at}))
        found.append(answers(**{scale: short}))
    found.append(answers(recovery=0, sleep_quality=1, fatigue=5, soreness=5, stress=5))
    found.append(answers(fatigue=4, stress=4, illness="above_neck", injury_strength="limits"))
    found.append({**answers(fatigue=5), "notes": "never read", "pain_location": "never read"})
    found.append({"recovery": 2})  # an unusual entry: missing answers are not past anything
    return found


SHORT_LIST = [
    None,
    answers(),
    answers(illness="below_neck_or_fever"),
    answers(illness="above_neck"),
    answers(injury_running="limits"),
    answers(injury_running="prevents"),
    answers(injury_strength="limits"),
    answers(injury_strength="prevents"),
    answers(fatigue=4),
    answers(fatigue=4, stress=4),
]


def picked(plan: dict, check_in: dict | None) -> dict:
    """The resolution without the lines every case of a plan shares (info and footer are copied
    from the plan unchanged; a test checks that)."""
    found = resolve(plan, check_in)
    assert found["info"] == plan["info"] and found["footer"] == plan["footer"]
    return {key: value for key, value in found.items() if key not in ("info", "footer")}


def build_fixture(tmp_path) -> dict:
    made = plans(tmp_path)
    cases = [
        {"plan": index, "answers": check_in, "expected": picked(plan, check_in)}
        for index, plan in enumerate(made)
        for check_in in (check_ins() if index in FULL_LISTS else SHORT_LIST)
    ]
    return {"plans": made, "cases": cases}


def test_shared_fixture_is_current(tmp_path):
    """The phone's tests read this file. Rewrite it with COACH_WRITE_FIXTURES=1."""
    fixture = build_fixture(tmp_path)
    outcomes = {case["expected"]["running"]["outcome"] for case in fixture["cases"]}
    assert outcomes == set(OUTCOMES)  # every running line is picked at least once

    def line(value) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    # One plan and one case per line, so a change reads as a small diff.
    text = (
        '{"plans":[\n'
        + ",\n".join(line(plan) for plan in fixture["plans"])
        + '\n],"cases":[\n'
        + ",\n".join(line(case) for case in fixture["cases"])
        + "\n]}\n"
    )
    if os.environ.get("COACH_WRITE_FIXTURES") == "1":
        FIXTURE.write_text(text, encoding="utf-8")
    assert FIXTURE.exists(), "run once with COACH_WRITE_FIXTURES=1"
    assert json.loads(FIXTURE.read_text(encoding="utf-8")) == fixture


def test_the_fixture_holds_both_rules_versions_and_every_rung(tmp_path):
    """The phone's resolution is checked on M9's strength lines and on the planner's: every
    rung, the floor, the planner's own step and none (rules version 3)."""
    fixture = build_fixture(tmp_path)
    assert [plan["rules_version"] for plan in fixture["plans"]] == [2, 2, 2, 3, 3, 3, 3, 4, 4]
    v3 = [c["expected"]["strength"] for c in fixture["cases"] if c["plan"] >= 3]
    assert {s["rung"] for s in v3} == {None, 0, 1, 2, 3, 4}
    assert any("the floor (cap, judgement)" in " ".join(s["parts"]) for s in v3)
    assert any("two poor sessions" in " ".join(s["parts"]) for s in v3)
    v2 = [c["expected"]["strength"] for c in fixture["cases"] if c["plan"] < 3]
    assert all("rung" not in s for s in v2)  # M9's cards resolve exactly as before
    # D109: both micro lines on the micro day, none on other days or before rules version 4.
    micro = {c["expected"]["strength"].get("micro") for c in fixture["cases"] if c["plan"] == 7}
    assert micro == {*texts.MICRO_LINES, None}  # None: the days M9 calls none
    others = [c["expected"]["strength"] for c in fixture["cases"] if c["plan"] != 7]
    assert not any("micro" in s for s in others)


def test_the_outcome_list_is_the_phones():
    source = REFEREE_JS.read_text(encoding="utf-8")
    block = re.search(r"export const OUTCOMES = \[(.*?)\];", source, re.S).group(1)
    assert re.findall(r'"(\w+)"', block) == list(OUTCOMES)


def test_worker_top_level_keys_equal_the_snapshots():
    """The Worker checks the snapshot's top-level keys: they must be the PC's (acceptance 7)."""
    source = WORKER_SNAPSHOT_JS.read_text(encoding="utf-8")
    block = re.search(r"const KINDS = \{(.*?)\};", source, re.S).group(1)
    worker_keys = set(re.findall(r"^\s*(\w+):", block, re.M))
    top_level = {path for path in snap.ALLOWED_PATHS if "." not in path and "[" not in path}
    assert worker_keys == top_level
