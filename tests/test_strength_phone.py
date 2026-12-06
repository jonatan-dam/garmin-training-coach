"""M15 acceptance 8 and 9 (the PC's half): the snapshot's `strength` block. Its keys are on the
allowlist, it stays under the size limit with made-up plans for every session (and the
referee's two cards), and `coach update` makes it in practice and live, stores only in live,
and says on the phone when the planner is off. Made-up data only."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from coach.analysis import views
from coach.phone import snapshot as snap
from coach.phone.update import FAILED, OK, run_update
from coach.strength.rules_file import LIFT_COLUMNS
from coach.strength.service import make
from coach.strength.settings import StrengthConfig, StrengthSettings
from coach.strength.store import StrengthStore
from tests.dashboard_data import write_processed
from tests.strength_data import copy_folder
from tests.test_phone_update import (  # noqa: F401  (fixtures)
    SAFE_DETAIL,
    phone_settings,
    statuses,
    world,
)
from tests.test_referee_phone import plans as referee_plans

CET = timezone(timedelta(hours=1))
TODAY = date(2026, 11, 4)


def big_folder(path, tier3: int = 3):
    """The made-up rules with the most lifts the caps allow (one tier-1, one tier-2 and `tier3`
    tier-3 lifts per session), 60-character names and long notes: a snapshot's worst case."""
    copy_folder(path)
    rows = [",".join(LIFT_COLUMNS)]
    for session in ("X", "Y", "Z"):
        for order, tier in enumerate((1, 2) + (3,) * tier3, start=1):
            name = f"Made-up lift {session}{order} " + "x" * 60
            reps = {1: "5", 2: "12", 3: ""}[tier]
            span = "13,17" if tier == 3 else ","
            note = "a made-up note " + "y" * 100
            rows.append(
                f"{name[:60]},{tier},{session},{order},2.5,lower,no,{reps},{span},88.5,{note},"
            )
    (path / "lifts.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("tier3", [3, 4])  # the default cap, and a raised one
def test_the_block_fits_the_allowlist_and_the_size_limit(settings, tmp_path, tier3):
    write_processed(settings, pd.Timestamp(TODAY))
    tables = views.load_tables(settings.processed_dir)
    folder = big_folder(tmp_path / "strength", tier3)
    config = StrengthConfig(
        mode="practice", folder=str(folder), settings=StrengthSettings(max_tier3=tier3)
    )
    made = make(replace(settings, strength=config), tables, datetime(2026, 11, 4, 7, tzinfo=CET))
    block = made.block
    assert block is not None and len(block["lifts"]) == 3 * (2 + tier3)
    unknown = snap.key_paths({"strength": block}) - snap.ALLOWED_PATHS
    assert unknown == set()
    # The two largest cards, so rules version 3's planner block counts too (D106).
    cards = sorted(referee_plans(tmp_path / "referee"), key=lambda c: len(json.dumps(c)))
    snapshot = snap.build_snapshot(
        tables,
        TODAY,
        settings.recovery,
        published_at=datetime(2026, 11, 4, 7, tzinfo=CET),
        cards=cards[-2:],
        strength=block,
    )
    body = snap.encode(snapshot)
    assert len(body) < snap.MAX_BYTES, f"{len(body)} bytes"
    # Recorded for the build report: the made-up worst case and its share of the limit.
    print(f"snapshot with {len(block['lifts'])} made-up lifts and two cards: {len(body)} bytes")


def test_bodyweight_lifts_carry_the_added_load_only(settings, tmp_path):
    folder = copy_folder(tmp_path / "strength")
    config = StrengthConfig(mode="practice", folder=str(folder))
    made = make(
        replace(settings, strength=config),
        views.load_tables(settings.processed_dir),
        datetime(2026, 12, 1, 7, tzinfo=CET),
    )
    eight = next(x for x in made.block["lifts"] if x["lift"] == "Lift Eight")
    assert eight["added_load"] is True and eight["kg"] == 10.0 and eight["warmup"] == []
    assert "body_weight" not in str(made.block) and "weight_kg" not in str(made.block)


def strength_settings(base, folder, mode: str):
    return replace(base, strength=StrengthConfig(mode=mode, folder=str(folder)))


def test_update_in_practice_publishes_plans_and_stores_nothing(world, phone_settings, tmp_path):  # noqa: F811
    _garmin, worker, services, _clock = world
    found = strength_settings(phone_settings, copy_folder(tmp_path / "s"), "practice")
    run = run_update(found, services)
    assert ("strength", OK) in statuses(run)
    assert run.step("strength").detail == "practice: 3 sessions planned."
    published = worker.published["strength"]
    assert published["mode"] == "practice" and [s["session"] for s in published["sessions"]] == [
        "X",
        "Y",
        "Z",
    ]
    assert not found.strength_db_path.exists()
    # The update log keeps the step's mode and counts only (as every step's).
    for line in found.update_log_path.read_text(encoding="utf-8").splitlines():
        for step in json.loads(line)["steps"]:
            assert SAFE_DETAIL.match(step["detail"]), step["detail"]


def test_update_live_stores_records_the_switch_and_the_publish(world, phone_settings, tmp_path):  # noqa: F811
    _garmin, worker, services, _clock = world
    found = strength_settings(phone_settings, copy_folder(tmp_path / "s"), "live")
    run = run_update(found, services)
    assert run.step("strength").detail == "live: 3 sessions planned. A new plan stored."
    with StrengthStore(found.strength_db_path) as store:
        assert len(store.plans()) == 1
        assert store.switch_date() == "2026-11-04"
        assert list(store.published()) == [1]
        ref = store.plans()[0].ref
    assert worker.published["strength"]["plan"] == ref
    assert (found.backup_dir / found.strength_db_path.name).exists()


def test_update_with_a_broken_folder_says_so_on_the_phone(world, phone_settings, tmp_path):  # noqa: F811
    _garmin, worker, services, _clock = world
    folder = copy_folder(tmp_path / "s")
    (folder / "tables" / "grades.csv").write_text("tier,rm\n", encoding="utf-8")
    run = run_update(strength_settings(phone_settings, folder, "practice"), services)
    assert ("strength", FAILED) in statuses(run)
    assert "problems (`coach strength check` on the PC)" in run.step("strength").detail
    assert "strength" not in worker.published
    assert any(p.startswith("The strength planner is off") for p in worker.published["problems"])


def test_update_with_strength_off_leaves_the_block_out(world, phone_settings):  # noqa: F811
    _garmin, worker, services, _clock = world
    run = run_update(phone_settings, services)
    assert run.step("strength").detail.startswith("off")
    assert "strength" not in worker.published


# --- the switch: referee rules version 3 (stage 3, D106) ---------------------------------------


def live_referee(base, folder, switch_date: str | None = None):
    from coach.recommend.settings import RefereeConfig

    config = StrengthConfig(mode="live", switch_date=switch_date, folder=str(folder))
    return replace(base, strength=config, referee=RefereeConfig(enabled=True))


def test_live_cards_follow_the_planner_from_the_switch_date(world, phone_settings, tmp_path):  # noqa: F811
    """The strength step runs first; the card for the switch date and after is made under rules
    version 3 with the session the phone gets, the card before it stays version 2."""
    _garmin, worker, services, _clock = world
    found = live_referee(phone_settings, copy_folder(tmp_path / "s"), "2026-11-05")
    run = run_update(found, services)
    names = [step.name for step in run.steps]
    assert names.index("strength") < names.index("referee") < names.index("publish")
    cards = worker.published["cards"]
    assert [(c["date"], c["rules_version"]) for c in cards] == [
        ("2026-11-04", 2),
        ("2026-11-05", 3),
    ]
    assert "planner" not in cards[0]["strength"]
    planner = cards[1]["strength"]["planner"]
    assert planner["session"] == worker.published["strength"]["next"] == "X"
    assert planner["lines"][0] == "Session X, rung 0: as planned."
    from coach.recommend.store import RefereeStore

    with RefereeStore(found.referee_db_path) as store:
        stored = {c.card_date: c for c in store.cards()}
        facts = stored["2026-11-05"].facts["strength"]
        with StrengthStore(found.strength_db_path) as strength_store:
            assert facts["plan"] == strength_store.plans()[0].ref
        assert facts["switch_date"] == "2026-11-05" and "strength" not in stored["2026-11-04"].facts


def test_practice_leaves_the_cards_on_m9s_strength_line(world, phone_settings, tmp_path):  # noqa: F811
    """Acceptance 12: practice stores nothing and the card's strength line stays M9's."""
    from coach.recommend.settings import RefereeConfig

    _garmin, worker, services, _clock = world
    found = replace(
        strength_settings(phone_settings, copy_folder(tmp_path / "s"), "practice"),
        referee=RefereeConfig(enabled=True),
    )
    run_update(found, services)
    assert [c["rules_version"] for c in worker.published["cards"]] == [2, 2]
    assert not found.strength_db_path.exists()


def test_earlier_cards_stay_and_replay_reproduces_both(world, phone_settings, tmp_path):  # noqa: F811
    """Acceptance 12: rules version 3 from the switch date, earlier cards unchanged; the replay
    recomputes each card under its own version."""
    from coach.recommend.reports import replay_text
    from coach.recommend.settings import RefereeConfig
    from coach.recommend.store import RefereeStore

    _garmin, _worker, services, clock = world
    folder = copy_folder(tmp_path / "s")
    practice = replace(
        strength_settings(phone_settings, folder, "practice"), referee=RefereeConfig(enabled=True)
    )
    run_update(practice, services)
    with RefereeStore(practice.referee_db_path) as store:
        before = {c.id: (c.rules_version, c.plan) for c in store.cards()}
    assert {version for version, _plan in before.values()} == {2}
    clock.moment += timedelta(hours=1)
    run_update(live_referee(phone_settings, folder), services)  # the switch: today
    with RefereeStore(practice.referee_db_path) as store:
        cards = store.cards()
        assert {c.id: (c.rules_version, c.plan) for c in cards if c.id in before} == before
        assert [(c.card_date, c.rules_version) for c in cards if c.id not in before] == [
            ("2026-11-04", 3),
            ("2026-11-05", 3),
        ]
        text = replay_text(store, {}, 2, date(2026, 11, 5))
    assert "all stored cards reproduced" in text and "skipped" not in text


def test_card_facts_see_reviews_done_by_then_only():
    from coach.strength.service import card_facts

    block = {
        "plan": "made-up",
        "next": "Y",
        "poor_steps": 0,
        "poor_part": None,
        "recent": ["2026-11-01", "2026-11-03"],
        "context": {"rung_starts": [1, 2, 3, 4], "max_sessions_7d": 3, "min_rest_days": 1},
    }
    reviews = [
        {"done_at": "2026-11-30T20:00:00+01:00", "period_from": "x", "period_to": "y"},
        {"done_at": "2026-12-28T20:00:00+01:00", "period_from": "x", "period_to": "y"},
    ]
    made = datetime(2026, 12, 1, 7, tzinfo=CET)
    facts = card_facts(block, "2026-11-02", reviews, (4, 12), made)
    assert facts == {
        "switch_date": "2026-11-02",
        "plan": "made-up",
        "session": "Y",
        "poor_steps": 0,
        "poor_part": None,
        "session_dates": ["2026-11-01", "2026-11-03"],
        "rung_starts": [1, 2, 3, 4],
        "max_sessions_7d": 3,
        "min_rest_days": 1,
        "review_weeks": [4, 12],
        "last_review": "2026-11-30",
    }
