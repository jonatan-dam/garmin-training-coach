"""M15 scope 12 and acceptance 13: `coach strength init`, `check`, `setup`, `plan`, `card`,
`replay`, `review` and `note` on a made-up folder, and what each says when something is
missing. Made-up data only."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import date, datetime

import pandas as pd
import pytest

from coach import cli
from coach.storage.parquet_io import write_parquet
from coach.strength.rules_file import LIFTS_FILE, LIFTS_PROPOSED, MICRO_FILE, parse_lifts
from coach.strength.settings import StrengthConfig
from coach.strength.setup import lifts_csv
from coach.strength.store import StrengthStore
from coach.transform.macrofactor import SET_COLUMNS
from tests.micro_data import MICRO_CSV, moved
from tests.strength_data import copy_folder, rm_lift, rules, session
from tests.test_strength_log import entry_of
from tests.test_strength_record import log


@pytest.fixture
def strength(settings, tmp_path, monkeypatch):
    folder = tmp_path / "strength"
    found = replace(settings, strength=StrengthConfig(mode="practice", folder=str(folder)))
    monkeypatch.setattr("coach.strength.commands.load_settings", lambda: found)
    return found


def run(*args) -> int:
    return cli.main(["strength", *args])


def test_init_writes_templates_once(strength, capsys):
    assert run("init") == 0
    assert "Wrote 6 empty templates" in capsys.readouterr().out
    assert (strength.strength_dir / "tables" / "grades.csv").exists()
    assert run("init") == 0
    assert "Nothing to write" in capsys.readouterr().out


def test_check_on_a_made_up_folder_and_on_an_empty_one(strength, capsys):
    assert run("check") == 1
    assert "problem: no rules.toml in the strength folder" in capsys.readouterr().out
    copy_folder(strength.strength_dir)
    assert run("check", "--show") == 0
    out = capsys.readouterr().out
    assert "Rules file: version 7 of 2026-01-15" in out
    assert "  The planner: on" in out and "Lifts: 9 (session X 3, session Y 3, session Z 3)." in out
    assert "tables/grades.csv: per tier and RM" in out
    assert "  Micro-sessions: off (nothing to plan: no micro.csv items and no lift marked" in out


def test_check_reads_the_micro_list(strength, capsys):
    """D109: the checker validates micro.csv like the other files; its problems turn
    micro-sessions off, never the main plans."""
    folder = copy_folder(strength.strength_dir)
    found = parse_lifts(
        (folder / LIFTS_FILE).read_text(encoding="utf-8"),
        rules(),
        strength.strength.settings.tier_limits(),
    )
    (folder / LIFTS_FILE).write_text(lifts_csv(moved(found.lifts)), encoding="utf-8")
    assert run("check") == 0
    out = capsys.readouterr().out
    assert "Micro list: 0 items (0 add, 0 practice, 0 mobility); 2 lifts moved from the" in out
    assert "  Micro-sessions: on (Mon, Tue, Wed, Thu, Fri)" in out
    (folder / MICRO_FILE).write_text(MICRO_CSV, encoding="utf-8")
    assert run("check") == 0
    out = capsys.readouterr().out
    assert "Micro list: 6 items (2 add, 2 practice, 2 mobility); 2 lifts moved" in out
    (folder / MICRO_FILE).write_text(MICRO_CSV + "Item Up,add,,upper,12,20,1,6,2,\n")
    assert run("check") == 1
    out = capsys.readouterr().out
    assert "problem: micro.csv: `Item Up` is listed twice" in out
    assert "  The planner: on" in out
    assert "  Micro-sessions: off until micro.csv checks (the main plans are not affected)" in out
    (folder / MICRO_FILE).write_text(MICRO_CSV, encoding="utf-8")
    (folder / LIFTS_FILE).write_text(lifts_csv(moved(found.lifts)) + "Bad Lift,9\n")
    assert run("check") == 1
    out = capsys.readouterr().out
    assert "  The planner: off until lifts.csv checks too" in out
    assert "  Micro-sessions: off while the planner is off" in out


def made_up_sets() -> pd.DataFrame:
    rows = []

    def add(day, exercise, kg, reps, rir):
        rows.append(
            {
                "date": pd.Timestamp(day),
                "workout_index": 0,
                "set_index": len(rows),
                "exercise": exercise,
                "group_tag": None,
                "set_type": "standard",
                "side": None,
                "weight_kg": kg,
                "reps": reps,
                "rir": rir,
                "duration_s": None,
                "distance_m": None,
                "base_weight_kg": 20.0,
                "export_ts": pd.Timestamp("2026-11-27"),
            }
        )

    for day in ("2026-11-10", "2026-11-17", "2026-11-24"):
        add(day, "Bench Press", 95.0, 6, 2)
        add(day, "Bench Press", 97.5, 5, 2)
        add(day, "Cable Pull", 40.0, 10, 1)
        add(day, "Leg Curl", 30.0, 12, None)
        add(day, "Leg Curl", 30.0, 12, None)
        add(day, "Hinge Thing", 120.0, 5, 3)
    add("2026-11-24", "Bench Press", 100.0, 5, 2)  # the last set with reps in reserve
    add("2026-11-24", "Calf Raise", 50.0, 15, 2)
    return pd.DataFrame(rows).astype(SET_COLUMNS)


def test_setup_proposes_lifts_from_the_history(strength, capsys, monkeypatch):
    monkeypatch.setattr("coach.strength.commands._now", lambda: datetime(2026, 11, 28, 9))
    copy_folder(strength.strength_dir)
    (strength.strength_dir / LIFTS_FILE).unlink()
    write_parquet(made_up_sets(), strength.processed_dir / "mf_sets.parquet")
    strength.exercise_regions_path.write_text(
        "exercise,region,calisthenics,body_weight_share,reviewed,basis\n"
        "Bench Press,upper,no,,yes,muscles\nLeg Curl,lower,no,,yes,muscles\n",
        encoding="utf-8",
    )
    assert run("setup") == 0
    out = capsys.readouterr().out
    assert "Proposed 5 lifts (5 with a starting estimate)" in out
    check = parse_lifts(
        (strength.strength_dir / LIFTS_FILE).read_text(encoding="utf-8"),
        rules(),
        strength.strength.settings.tier_limits(),
    )
    assert check.ok, check.problems
    by_name = {x.lift: x for x in check.lifts}
    assert [(x.lift, x.tier, x.session) for x in check.lifts] == [
        ("Bench Press", 1, "X"),
        ("Cable Pull", 2, "X"),
        ("Leg Curl", 3, "X"),
        ("Hinge Thing", 1, "Y"),
        ("Calf Raise", 3, "Y"),
    ]
    # The last set with reps in reserve, 100 kg × 5 with 2 left, gives for 4 reps with 2 left
    # 100 × (1 + 7/30) / (1 + 6/30), rounded down to the 2.5 kg step the history shows.
    expected = math.floor(100 * (1 + 7 / 30) / (1 + 6 / 30) / 2.5) * 2.5
    assert by_name["Bench Press"].estimate_kg == expected == 102.5
    assert by_name["Bench Press"].increment_kg == 2.5 and by_name["Bench Press"].region == "upper"
    # No set rated on the last day: its best set, 30 kg × 12, counts as done to the limit, for
    # 13 reps with 2 left (the slot's range tops at 13): 30 × (1 + 12/30) / (1 + 15/30) = 28.
    assert by_name["Leg Curl"].estimate_kg == 27.5
    assert "counted as done to the limit (a floor)" in by_name["Leg Curl"].estimate_note
    assert by_name["Leg Curl"].region == "lower"
    # A second run leaves the confirmed lifts alone.
    assert run("setup") == 0
    assert (strength.strength_dir / LIFTS_PROPOSED).exists()
    assert "already has lifts" in capsys.readouterr().out


def test_setup_without_history_finds_no_lifts(strength, capsys):
    copy_folder(strength.strength_dir)
    (strength.strength_dir / LIFTS_FILE).unlink()
    assert run("setup") == 0
    out = capsys.readouterr().out
    assert "Proposed 0 lifts" in out and "no lift from your history" in out


def test_plan_dry_run_and_live(strength, capsys):
    copy_folder(strength.strength_dir)
    assert run("plan", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "Session X" in out and "Nothing stored (--dry-run)." in out
    assert "Lift One (tier 1): 80 kg" in out
    assert not strength.strength_db_path.exists()
    live = replace(strength, strength=replace(strength.strength, mode="live"))
    import coach.strength.commands as commands

    commands.load_settings = lambda: live  # the fixture's monkeypatch restores it
    assert run("plan") == 0
    assert "Stored as a new plan." in capsys.readouterr().out
    with StrengthStore(live.strength_db_path) as store:
        assert len(store.plans()) == 1


def test_plan_says_why_it_is_off(strength, capsys):
    assert run("plan", "--dry-run") == 1
    assert "The planner is off" in capsys.readouterr().out


def test_card_text_and_page(strength, capsys, monkeypatch):
    # The plan's days start on the clock's day: a fixed clock keeps the card's date in them.
    monkeypatch.setattr(
        "coach.strength.commands._now", lambda: datetime(2026, 12, 3, 9).astimezone()
    )
    copy_folder(strength.strength_dir)
    assert run("card", "--session", "Y", "--date", "2026-12-03") == 0
    out = capsys.readouterr().out
    assert out.startswith("Session Y, rung 0")
    assert "Lift Four (tier 1): 60 kg" in out and "Warm-up: 22.5×5, 40×2" in out
    assert "Made-up in-session rules" in out and "Not medical advice" in out
    page = (strength.db_dir / "strength_card.html").read_text(encoding="utf-8")
    assert page.startswith("<!doctype html>") and "<script" not in page and "http" not in page
    assert "Lift Four (tier 1)" in page
    with pytest.raises(SystemExit):
        run("card", "--session")


def test_note_replay_and_review(strength, capsys):
    copy_folder(strength.strength_dir)
    assert run("replay") == 0
    assert "No stored strength plans yet" in capsys.readouterr().out
    assert run("note", "a", "made-up", "reason") == 0
    with StrengthStore(strength.strength_db_path) as store:
        assert [n["text"] for n in store.notes()] == ["a made-up reason"]
    past = date(2026, 11, 2)  # before any clock this test runs on
    log(strength, session(past, rm_lift(rm=(4, "middle"))))
    assert run("review", "--from", "2026-11-02", "--to", "2026-11-08") == 0
    out = capsys.readouterr().out
    assert (
        "Sessions: 1 (live 1)." in out and "Recorded as a review of 2026-11-02 .. 2026-11-08" in out
    )
    with StrengthStore(strength.strength_db_path) as store:
        assert len(store.reviews()) == 1
    assert run("replay", "--set", "nonsense=1") == 1
    assert entry_of  # the log helper is the one the record tests use
