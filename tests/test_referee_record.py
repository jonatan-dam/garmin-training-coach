"""M9: facts from the processed tables, the record and the commands (acceptance 3, 4, 5 and 10).
Nothing here is real: the tables come from the made-up athlete (tests/dashboard_data.py) and the
hand-made facts of test_referee_rules.py."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from coach import cli
from coach.analysis import views
from coach.config import Settings
from coach.pipeline import REFEREE_NAME, export_referee, rebuild
from coach.recommend import reports
from coach.recommend.card import make_plan, resolve
from coach.recommend.facts import gather_facts
from coach.recommend.referee import (
    cards_for_update,
    check_in_for,
    make_card,
    record_phone_picks,
    show_in_cli,
)
from coach.recommend.settings import RefereeSettings
from coach.recommend.store import RefereeStore, referee_table
from coach.recommend.texts import LEG_RULE_PLANNER
from coach.storage.catalog import Catalog
from coach.strength.store import StrengthStore
from tests.dashboard_data import write_config, write_processed
from tests.strength_data import copy_folder
from tests.test_referee_rules import facts_for, planner_facts, span

TODAY = date(2026, 11, 4)  # a Wednesday; the made-up check-ins are submitted at 06:10 UTC
ZONE = timezone(timedelta(hours=1))
S = RefereeSettings()


def at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=ZONE)


def athlete(tmp_path, **options) -> tuple[Settings, views.Tables]:
    """The made-up athlete's tables, without a referee record: these tests make their own."""
    settings = Settings(data_dir=tmp_path / "TrainingData", db_dir=tmp_path / "local")
    write_processed(settings, pd.Timestamp(TODAY), referee=False, **options)
    return settings, views.load_tables(settings.processed_dir)


@pytest.fixture
def made_up(tmp_path):
    return athlete(tmp_path)


# --- facts ------------------------------------------------------------------------------------


def test_facts_from_the_tables(made_up):
    _settings, tables = made_up
    facts = gather_facts(tables, TODAY, at(TODAY, 7))
    days = facts["days"]
    assert days["first"] == (TODAY - timedelta(days=56)).isoformat()
    assert all(len(days[name]) == 56 for name in days if name != "first")
    load = tables.get("daily_load").set_index("date")
    yesterday = pd.Timestamp(TODAY - timedelta(days=1))
    assert days["observed"][-1] == bool(load.loc[yesterday, "observed"])
    assert days["check_in"][-1] is not None  # the made-up athlete checks in every day
    assert facts["workouts_last_date"] == (TODAY - timedelta(days=9)).isoformat() or (
        facts["workouts_last_date"] < TODAY.isoformat()
    )
    make_plan(facts, S)  # a plan can always be made from them


def test_no_look_ahead(made_up):
    """Acceptance 3: later data leaves the facts, and so the card, unchanged."""
    _settings, tables = made_up
    day = TODAY - timedelta(days=10)
    made_at = at(day - timedelta(days=1), 20)
    before = gather_facts(tables, day, made_at)

    later = views.Tables(dict(tables.frames))
    sessions = later.frames["session_load"]
    extra = sessions.iloc[-1:].copy()
    extra["date"] = pd.Timestamp(day)  # a session on the card's own date
    extra["elevation_gain_m"] = 999.0
    later.frames["session_load"] = pd.concat([sessions, extra], ignore_index=True)
    load = later.frames["daily_load"].copy()
    load.loc[load["date"] >= pd.Timestamp(day), "run_all_trimp"] = 999.0
    later.frames["daily_load"] = load
    morning = later.frames["journal_morning"]
    late = morning[morning["entry_date"] == pd.Timestamp(day - timedelta(days=2))].copy()
    late["fatigue"] = 5
    late["submitted_at_utc"] = pd.Timestamp(made_at).tz_convert("UTC") + pd.Timedelta(hours=1)
    later.frames["journal_morning"] = pd.concat([morning, late], ignore_index=True)

    assert gather_facts(later, day, made_at) == before
    assert make_plan(gather_facts(later, day, made_at), S) == make_plan(before, S)


def test_missing_tables_give_a_card_that_says_so():
    facts = gather_facts(views.Tables(), TODAY, at(TODAY, 7))
    found = resolve(make_plan(facts, RefereeSettings(race_date=None)), None)
    assert found["running"]["outcome"] == "no_check_in"
    assert found["strength"]["steps"] == 0  # base: no phase recorded
    joined = " ".join(found["info"])
    assert "too few watch days" in joined and "No watch trend" in joined
    assert "No race date" in joined and "No MacroFactor workout export" in joined
    assert "No climb target yet" in found["climbing"]


def test_without_journal_or_macrofactor(tmp_path):
    _settings, tables = athlete(tmp_path, journal=False, macrofactor=False)
    assert check_in_for(tables, TODAY) is None
    found = resolve(make_plan(gather_facts(tables, TODAY, at(TODAY, 7)), S), None)
    assert found["running"]["outcome"] == "no_check_in"
    # The strength line still works: it is relative to MacroFactor's own plan.
    assert found["strength"]["none"] is False and found["strength"]["steps"] >= 0
    assert "MacroFactor plans" in found["strength"]["text"]
    assert any("No MacroFactor workout export" in line for line in found["info"])


# --- the record -------------------------------------------------------------------------------


def test_record_is_append_only(tmp_path, made_up):
    _settings, tables = made_up
    with RefereeStore(tmp_path / "referee.sqlite") as store:
        card, _ = make_card(store, tables, TODAY, at(TODAY, 7), S)
        store.add_phase("build", TODAY, at(TODAY, 7).isoformat())
        for statement in (
            "UPDATE cards SET plan = '{}'",
            "DELETE FROM cards",
            "DELETE FROM phases",
            "UPDATE phases SET phase = 'taper'",
        ):
            with pytest.raises(sqlite3.DatabaseError, match="append-only"):
                store._conn.execute(statement)
        assert store.card(card.id).plan == card.plan


def test_identical_cards_are_stored_once(tmp_path, made_up):
    _settings, tables = made_up
    with RefereeStore(tmp_path / "referee.sqlite") as store:
        first, new = make_card(store, tables, TODAY, at(TODAY, 7), S)
        again, new_again = make_card(store, tables, TODAY, at(TODAY, 8), S)
        assert new and not new_again and again.id == first.id
        assert again.made_at == first.made_at  # the card shown is the one made at 7
        store.add_phase("build", TODAY - timedelta(days=3), at(TODAY, 8).isoformat())
        changed, new_phase = make_card(store, tables, TODAY, at(TODAY, 9), S)
        assert new_phase and changed.id != first.id
        assert changed.plan["strength"]["parts"][0].startswith(
            "Garmin's phase: build, recorded 1 Nov"
        )
        other, new_settings = make_card(
            store, tables, TODAY, at(TODAY, 9), RefereeSettings(steps_build=2)
        )
        assert new_settings and other.plan["strength"]["parts"][0].endswith(": 2")
        assert len(store.cards()) == 3


def test_phase_recorded_later_is_not_in_an_earlier_card(tmp_path, made_up):
    _settings, tables = made_up
    with RefereeStore(tmp_path / "referee.sqlite") as store:
        store.add_phase("build", TODAY - timedelta(days=1), at(TODAY, 12).isoformat())
        early, _ = make_card(store, tables, TODAY, at(TODAY, 7), S)
        assert "base, nothing recorded yet" in early.plan["strength"]["parts"][0]
        store.add_phase("peak", TODAY + timedelta(days=5), at(TODAY, 12).isoformat())
        late, _ = make_card(store, tables, TODAY, at(TODAY, 13), S)
        assert "build" in late.plan["strength"]["parts"][0]  # peak starts after the card's date


def test_phone_pick_is_recorded_once_from_the_synced_check_in(tmp_path, made_up):
    _settings, tables = made_up
    found = check_in_for(tables, TODAY)
    assert found is not None and found.submitted_at == pd.Timestamp("2026-11-04T06:10:00Z")
    with RefereeStore(tmp_path / "referee.sqlite") as store:
        (today_card, tomorrow_card), added = cards_for_update(store, tables, at(TODAY, 6), S)
        assert added == 2 and today_card.card_date == TODAY.isoformat()
        assert tomorrow_card.card_date == (TODAY + timedelta(days=1)).isoformat()
        assert record_phone_picks(store, tables, at(TODAY, 6, 30)) == 0  # nothing published yet
        store.add_published([today_card.id, tomorrow_card.id], at(TODAY, 6, 1).isoformat())
        assert record_phone_picks(store, tables, at(TODAY, 8)) == 1
        assert record_phone_picks(store, tables, at(TODAY, 9)) == 0
        [shown] = store.shown()
        assert shown.place == "phone" and shown.check_in_entry == found.entry_id
        assert shown.resolved == resolve(today_card.plan, found.answers)
        record = store.of_record()[TODAY.isoformat()]
        assert record.check_in == found.answers and record.shown.id == shown.id
        assert "notes" not in shown.check_in and "pain_location" not in shown.check_in


def test_cli_card_is_recorded_and_counts_for_its_date(tmp_path, made_up):
    _settings, tables = made_up
    with RefereeStore(tmp_path / "referee.sqlite") as store:
        card, _ = make_card(store, tables, TODAY, at(TODAY, 18), S)
        resolved = show_in_cli(store, card, tables, at(TODAY, 18))
        assert resolved["check_in"] is True
        table = referee_table(store)
    assert list(table["date"]) == [pd.Timestamp(TODAY)]
    assert table.loc[0, "shown_on"] == "cli" and bool(table.loc[0, "check_in"])


def test_rebuild_writes_referee_parquet_and_never_makes_a_card(tmp_path, made_up):
    settings, tables = made_up
    assert export_referee(settings) is None
    assert not (settings.processed_dir / REFEREE_NAME).exists()
    assert not settings.referee_db_path.exists()
    with RefereeStore(settings.referee_db_path) as store:
        make_card(store, tables, TODAY, at(TODAY, 7), S)
    with Catalog(settings.catalog_path) as catalog:
        result = rebuild(settings, catalog)
    assert result.referee_rows == 1
    with RefereeStore(settings.referee_db_path) as store:
        assert len(store.cards()) == 1
    table = pd.read_parquet(settings.processed_dir / REFEREE_NAME)
    assert len(table) == 1 and table.loc[0, "running_outcome"] == "no_check_in"


# --- replay and review (acceptance 10) --------------------------------------------------------


def hand_made_store(path) -> RefereeStore:
    """Three cards: taper on Mon 9 Nov, build on Tue 10 Nov, base with a hard stretch on Wed 11."""
    store = RefereeStore(path)
    settings = RefereeSettings(race_date=None)
    days = [
        facts_for(date(2026, 11, 9), phase={"phase": "taper", "since": "2026-11-01"}),
        facts_for(date(2026, 11, 10), phase={"phase": "build", "since": "2026-11-01"}),
        facts_for(date(2026, 11, 11), check_in=span(1, 3, 1)),
    ]
    for facts in days:
        store.add_card(make_plan(facts, settings), facts, settings.as_dict())
    return store


def test_replay_with_unchanged_settings_reproduces_every_card(tmp_path):
    with hand_made_store(tmp_path / "r.sqlite") as store:
        text = reports.replay_text(store, {}, 4, date(2026, 11, 12))
    assert text.startswith("Replay of 3 days since ") and "all stored cards reproduced" in text


def test_replay_one_setting_changes_only_the_cards_it_affects(tmp_path):
    with hand_made_store(tmp_path / "r.sqlite") as store:
        text = reports.replay_text(store, {"steps_taper": 1}, 4, date(2026, 11, 12))
        assert "1 day would differ" in text
        assert "Mon 9 Nov" in text and "Tue 10 Nov" not in text and "Wed 11 Nov" not in text
        assert "2 sets fewer" in text and "→   1 set fewer" in text
        stretch = reports.replay_text(store, {"steps_check_ins": 0}, 4, date(2026, 11, 12))
        assert "1 day would differ" in stretch and "Wed 11 Nov" in stretch


OLD_FOOTER = [
    "Rules on facts Garmin and MacroFactor can't see; the amounts are judgement, not yet "
    "tested on you (M12).",
    "Not medical advice: for an injury or illness, a clinician's advice comes first.",
]


def test_cards_stored_with_the_old_footer_still_reproduce(tmp_path):
    """M12's note, section 9: the footer is not compared, so a replay with unchanged settings
    reproduces every stored card after the footer's change (acceptance 6)."""
    settings = RefereeSettings(race_date=None)
    with RefereeStore(tmp_path / "r.sqlite") as store:
        for on in (date(2026, 11, 9), date(2026, 11, 10)):
            facts = facts_for(on)
            plan = make_plan(facts, settings) | {"footer": OLD_FOOTER}
            card_id, _new = store.add_card(plan, facts, settings.as_dict())
            if on.day == 10:  # one shown with a check-in, its resolved card holding the old footer
                check_in = {"fatigue": 4}
                store.add_shown(card_id, f"{on}T07:00:00+01:00", "cli", "e1", check_in,
                                resolve(plan, check_in), f"{on}T07:00:00+01:00")  # fmt: skip
        assert all(r.resolved["footer"] == OLD_FOOTER for r in store.of_record().values())
        text = reports.replay_text(store, {}, 4, date(2026, 11, 12))
    assert "all stored cards reproduced" in text and "other lines differ" not in text


def _answers_week() -> views.Tables:
    """Next-day answers for the hand-made store's cards (made up):
    Mon 9: given Tue 10, too much, as it said; Tue 10: given Wed 11, about right, more than it
    said; Wed 11: entered on Fri 13 for Thu 12, so missing or late."""
    from tests.test_referee_evaluate import entry, journal

    return views.Tables(
        frames={
            "journal_morning": journal(
                entry(date(2026, 11, 10), "too_much", "as_said"),
                entry(date(2026, 11, 11), "about_right", "more"),
                entry(date(2026, 11, 12), "too_light", "as_said", submitted=date(2026, 11, 13)),
            )
        }
    )


def test_replay_shows_next_day_answers_and_counts_directions_by_hand(tmp_path):
    with hand_made_store(tmp_path / "r.sqlite") as store:
        tables = _answers_week()
        changes = {"steps_taper": 1, "steps_build": 2, "steps_check_ins": 0}
        text = reports.replay_text(store, changes, 4, date(2026, 11, 12), tables)
    # Mon 9: taper 2 -> 1 step, heavier, done as it said and too much. Tue 10: build 1 -> 2,
    # lighter, but "more than it said". Wed 11: the hard stretch 1 -> 0, heavier, no answer.
    assert "3 days would differ" in text
    assert "  next day: felt too much; as it said" in text
    assert "  next day: felt about right; more than it said" in text
    assert "  next day: missing or late" in text
    assert (
        "Beside your next-day answers, on training days done as the card said: lighter on 0 "
        "(too much 0, about right 0, too light 0), heavier on 1 (too much 1, about right 0, too "
        "light 0), mixed on 0 (too much 0, about right 0, too light 0), other lines only on 0. "
        "The other 2 differing days were not training days done as the card said, or lack an "
        "answer."
    ) in text
    assert text.endswith(
        "This shows where the two cards differ, not how the other card would have felt."
    )
    from tests.test_recovery import CAUSAL

    assert CAUSAL.search(text) is None  # M12 (acceptance 9)


def test_review_counts_the_next_day_answers_compared_with_the_card(tmp_path):
    with hand_made_store(tmp_path / "r.sqlite") as store:
        text = reports.review_text(
            store, _answers_week(), RefereeSettings(), date(2026, 11, 9), date(2026, 11, 11)
        )
    assert (
        "Training days by what you did compared with the card (2 with next-day answers as given; "
        "counts only):"
    ) in text
    lines = text.splitlines()
    as_said = next(line for line in lines if line.strip().startswith("as it said"))
    more = next(line for line in lines if line.strip().startswith("more than it said"))
    assert as_said.split()[-3:] == ["1", "0", "0"] and more.split()[-3:] == ["0", "1", "0"]
    from tests.test_recovery import CAUSAL

    # M12's lines only: M9's review says "claims no causes" on purpose.
    added = reports.compared_with_card_lines(_answers_week(), [date(2026, 11, 9)])
    assert added[0].startswith("Training days by what you did") and len(added) == 7
    assert CAUSAL.search("\n".join(added)) is None


def test_review_counts_equal_the_record(tmp_path):
    with hand_made_store(tmp_path / "r.sqlite") as store:
        table = referee_table(store)
        text = reports.review_text(
            store, views.Tables(), RefereeSettings(), date(2026, 11, 9), date(2026, 11, 11)
        )
    assert "Cards: 3 days with a card, 0 with a check-in." in text
    assert "Running: as is, no check-in 3." in text
    # Taper 2 steps on the 9th; build 1 on the 10th; the hard stretch 1 on the 11th.
    assert "Strength: 1 step 2, 2 steps 1, none 0." in text
    assert "Garmin's phase 2" in text and "check-in stretch 1" in text
    assert f"Changed Garmin's or MacroFactor's plan on {int(table['changed'].sum())} of 3" in text
    assert "claims no causes" in text


def test_review_and_table_by_rules_version(tmp_path):
    """Before the strength planner's switch the review counts M9's steps; from it, the
    planner's rungs, each on its own line (rules versions 2 and 3, D106)."""
    with hand_made_store(tmp_path / "r.sqlite") as store:
        settings = RefereeSettings(race_date=None)
        planner = planner_facts(switch_date="2026-11-12")
        for facts in (
            facts_for(date(2026, 11, 12), strength=planner),
            facts_for(
                date(2026, 11, 13),
                phase={"phase": "build", "since": "2026-11-01"},
                strength=planner,
            ),
        ):
            store.add_card(make_plan(facts, settings), facts, settings.as_dict())
        table = referee_table(store)
        text = reports.review_text(
            store, views.Tables(), settings, date(2026, 11, 9), date(2026, 11, 13)
        )
    assert list(table["rules_version"]) == [2, 2, 2, 3, 3]
    assert table["strength_rung"].isna().tolist() == [True, True, True, False, False]
    assert list(table["strength_rung"].dropna()) == [0, 1]
    assert [views._strength_word(row) for _, row in table.iterrows()] == [
        "2 sets fewer",
        "1 set fewer",
        "1 set fewer",
        "rung 0, as planned",
        "rung 1",
    ]
    assert "Strength, before the planner's switch: 1 step 2, 2 steps 1, none 0." in text
    assert "Strength, the planner's rungs from its switch: rung 0, as planned 1, rung 1 1" in text
    assert "Changed Garmin's plan or the planned strength session on 4 of 5 days." in text


# --- the commands -----------------------------------------------------------------------------


@pytest.fixture
def configured(tmp_path, monkeypatch):
    path = write_config(tmp_path)
    monkeypatch.setenv("COACH_CONFIG", str(path))
    settings = Settings(data_dir=tmp_path / "TrainingData", db_dir=tmp_path / "local")
    write_processed(settings, pd.Timestamp(TODAY), referee=False)
    clock = {"now": at(TODAY, 7, 30)}
    monkeypatch.setattr(cli, "_now", lambda: clock["now"])
    return settings, clock


def test_today_prints_the_card_and_records_it(configured, capsys):
    settings, _clock = configured
    assert cli.main(["today"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Today, Wed 4 Nov\nRunning   ")
    assert "Climbing  " in out and "Strength  " in out and "Leg exercises" in out
    assert "Not medical advice" in out
    assert (settings.backup_dir / "referee.sqlite").exists()
    assert (settings.processed_dir / REFEREE_NAME).exists()
    with RefereeStore(settings.referee_db_path) as store:
        assert [s.place for s in store.shown()] == ["cli"]


def test_today_under_the_planner_names_the_session_and_its_rung(configured, capsys, tmp_path):
    """Once `[strength] mode = live`, `coach today` records the switch, stores the plan and
    makes the card under rules version 3, as `coach update` does (D106)."""
    settings, _clock = configured
    folder = copy_folder(tmp_path / "strength")
    with (tmp_path / "config.toml").open("a", encoding="utf-8") as config:
        config.write(f"\n[strength]\nmode = 'live'\nfolder = '{folder}'\n")
    assert cli.main(["today"]) == 0
    out = capsys.readouterr().out
    strength = out.split("Strength  ", 1)[1].splitlines()
    assert strength[0].startswith("Session X, rung ")
    assert LEG_RULE_PLANNER in out and "MacroFactor" not in out
    with RefereeStore(settings.referee_db_path) as store:
        [card] = store.cards()
        assert card.rules_version == 3 and card.facts["strength"]["switch_date"] == "2026-11-04"
    with StrengthStore(settings.strength_db_path) as store:
        assert store.switch_date() == "2026-11-04" and len(store.plans()) == 1


def test_today_for_another_date_and_without_a_check_in(configured, capsys):
    assert cli.main(["today", "--date", "2026-11-05"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Card for, Thu 5 Nov") and "No check-in synced for this day" in out


def test_phase_then_today_shows_it(configured, capsys):
    assert cli.main(["phase", "build"]) == 0
    assert "Recorded Garmin's phase: build from Wed 4 Nov" in capsys.readouterr().out
    assert cli.main(["today"]) == 0
    assert "Garmin's phase: build, recorded 4 Nov: 1" in capsys.readouterr().out


def test_referee_history_replay_review_and_note(configured, capsys):
    settings, clock = configured
    assert cli.main(["referee"]) == 0
    assert "No referee cards yet" in capsys.readouterr().out
    assert cli.main(["today"]) == 0
    clock["now"] = at(TODAY + timedelta(days=1), 7)
    assert cli.main(["today"]) == 0
    capsys.readouterr()
    assert cli.main(["referee", "--history", "2"]) == 0
    out = capsys.readouterr().out
    assert "the last 2 weeks" in out and "2 Nov" in out
    assert cli.main(["referee", "replay"]) == 0
    assert "all stored cards reproduced" in capsys.readouterr().out
    assert cli.main(["referee", "replay", "--set", "steps_answer=0"]) == 0
    assert "would differ" in capsys.readouterr().out
    assert cli.main(["referee", "replay", "--set", "steps_answer=-1"]) == 1
    assert "steps_answer must be from 0 to 10" in capsys.readouterr().err
    assert cli.main(["referee", "review"]) == 0
    out = capsys.readouterr().out
    assert "Referee review, Wed 4 Nov .. Wed 4 Nov" in out and "Recorded as a review" in out
    assert cli.main(["referee", "note", "steps", "answer", "to", "0"]) == 0
    with RefereeStore(settings.referee_db_path) as store:
        assert [n["text"] for n in store.notes()] == ["steps answer to 0"]
        assert len(store.reviews()) == 1


def _processed(settings) -> dict:
    return {p.name: p.read_bytes() for p in settings.processed_dir.rglob("*") if p.is_file()}


def test_referee_evaluate_says_what_it_could_not_see(configured, capsys):
    """M12 (acceptance 8): every command runs and says what it could not see; `evaluate` writes
    only the evaluation record, backed up."""
    from coach.evaluate import referee as ev

    settings, _clock = configured
    before = _processed(settings)
    assert cli.main(["referee", "evaluate"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Referee evaluation, as of Wed 4 Nov 2026; note version 3\n")
    assert ev.NO_STRETCH in out and ev.NO_CARDS in out  # version 1 check-ins, no record
    for line in ev.FOOTER_LINES:
        assert line in out
    assert not settings.referee_db_path.exists()  # evaluate never makes the referee record
    assert settings.evaluation_db_path.exists()
    assert _processed(settings) == before


def test_referee_evaluate_stores_eval_from_at_the_first_version_3_entry(configured, capsys):
    from coach.evaluate.frozen import EvaluationStore

    settings, _clock = configured
    path = settings.processed_dir / "journal_morning.parquet"
    morning = pd.read_parquet(path)
    morning.loc[morning.index[-1], "questions_version"] = 3  # Wed 4 Nov's check-in
    morning.to_parquet(path)
    assert cli.main(["today"]) == 0
    capsys.readouterr()
    assert cli.main(["referee", "evaluate"]) == 0
    out = capsys.readouterr().out
    # X = Wed 4 Nov; X - 1 = Tue 3 Nov; the first Monday from then: Mon 9 Nov.
    assert "Stretches from Mon 9 Nov 2026" in out and "Stretch 1 starts Mon 9 Nov 2026." in out
    with EvaluationStore(settings.evaluation_db_path) as store:
        assert store.eval_from() == date(2026, 11, 9)
    assert (settings.backup_dir / "evaluation.sqlite").exists()


def test_settings_change_asks_for_a_note(configured, capsys, tmp_path):
    settings, clock = configured
    assert cli.main(["today"]) == 0
    config = tmp_path / "config.toml"
    config.write_text(config.read_text() + "[referee]\nsteps_answer = 2\n", encoding="utf-8")
    clock["now"] = at(TODAY, 9)
    assert cli.main(["today"]) == 0
    assert "Record why with `coach referee note" in capsys.readouterr().out
    assert cli.main(["referee", "note", "two steps per answer"]) == 0
    clock["now"] = at(TODAY, 10)
    capsys.readouterr()
    assert cli.main(["today"]) == 0
    assert "Record why" not in capsys.readouterr().out
