"""M15 acceptance 2: the rules file and tables. The checker accepts a complete made-up set and
rejects each fault: a missing row, an overlap, a cap below its goal, a wrong type, an unknown
key. Without a valid set the planner is off. Nothing here is anyone's program."""

from __future__ import annotations

import re

import pytest

from coach.strength.rules_file import (
    LIFT_COLUMNS,
    LIFTS_FILE,
    RULES_FILE,
    TABLES,
    check_files,
    check_folder,
    folder_files,
    parse_lifts,
    show_tables,
    write_templates,
)
from coach.strength.settings import StrengthSettings
from tests.strength_data import FIXTURE, copy_folder, rules

LIMITS = StrengthSettings().tier_limits()


def files() -> dict[str, str]:
    return folder_files(FIXTURE)


def edited(path: str, old: str, new: str) -> dict[str, str]:
    found = files()
    assert old in found[path], f"{old!r} not in {path}"
    found[path] = found[path].replace(old, new, 1)
    return found


def problems_of(found: dict[str, str]) -> list[str]:
    check = check_files(found)
    assert not check.ok
    return check.problems


def test_the_made_up_set_checks():
    check = check_folder(FIXTURE)
    assert check.ok, check.problems
    assert check.problems == []
    assert check.rules.version == 7 and check.rules.date == "2026-01-15"
    assert [part for part, _ in check.parts][-1] == "The planner"
    assert dict(check.parts)["The planner"] == "on"
    assert dict(check.parts)["Warm-ups"] == "your table"


def test_lookups_on_the_made_up_tables():
    r = rules()
    assert r.tiers_for(4) == {1, 2} and r.tiers_for(13) == {3} and r.tiers_for(30) == {3}
    assert r.kind_for(1, 4, "easy").name == "twos"  # the first matching row wins
    assert r.kind_for(1, 4, "middle").name == "ones"
    assert r.kind_for(2, 4, "hard").name == "ones"
    assert r.kind_for(2, 11, "easy").name == "most"
    assert r.kind_for(2, 12, "hard").name == "short"  # a kind reading the part rows
    assert r.kind_for(2, 5, "hard").name == "ones"
    short = r.kinds["short"]
    assert r.reps_for(9, short) == 3 and r.sets_for(9, "short") == r.sets_for(9, "part")
    assert r.sets_for(12, "part").sets == 5 and r.sets_for(20, "part").limit == 7  # 12+
    assert r.reps_for(7, r.kinds["part"]) == 3 and r.reps_for(4, r.kinds["ones"]) == 1
    assert r.grade_for(1, 4, 3) == "fine" and r.grade_for(1, 4, 9) == "over"
    assert r.grade_for(2, 8, 5) == "full"  # the 3+ row covers every tier-2 RM
    assert r.ladder("short") == ((40.0, 5), (70.0, 2))
    assert r.ladder(None) == r.plain_ladder


def test_the_sha256_follows_every_file():
    base = check_files(files()).rules.sha256
    changed = edited("tables/grades.csv", "1,4,3,3,fine", "1,4,3,3,fine\n")
    assert check_files(changed).rules.sha256 != base
    # Windows line endings alone are not a change.
    crlf = {name: text.replace("\n", "\r\n") for name, text in files().items()}
    assert check_files(crlf).rules.sha256 == base


@pytest.mark.parametrize(
    ("path", "old", "new", "expected"),
    [
        # a missing row
        ("tables/follow_up_sets.csv", "7,part,5,7\n", "", "no row for part at RM 7"),
        ("tables/follow_up_reps.csv", "9,most,6,3,5\n", "", "no row for most at RM 9"),
        ("tables/tier_bands.csv", "6,9,2\n", "", "no band covers RM 6 to 9"),
        ("tables/grades.csv", "1,4,3,3,fine\n", "", "no grade for 3 to 3 done"),
        # an overlap
        ("tables/tier_bands.csv", "6,9,2", "5,9,2", "overlaps another"),
        ("tables/grades.csv", "1,4,4,4,full", "1,4,3,4,full", "done counts overlap"),
        ("tables/follow_up_sets.csv", "4,ones,4,6", "4,ones,4,6\n4,ones,4,6", "RM 4 twice"),
        ("tables/follow_up_sets.csv", "11,part,5,7", "13,part,5,7", "above its open-ended row"),
        # a cap below its goal
        ("tables/follow_up_sets.csv", "4,ones,4,6", "4,ones,4,3", "below its goal of 4 sets"),
        ("tables/follow_up_reps.csv", "4,part,2,5,7", "4,part,2,5,4", "below its goal of 5"),
        # a wrong type
        ("tables/follow_up_sets.csv", "4,ones,4,6", "4,ones,four,6", "is not a whole number"),
        ("tables/tier_bands.csv", "6,9,2", "6,9,7", "should be tiers 1 to 3"),
        ("rules.toml", "longer_rest_s = 45", 'longer_rest_s = "45"', "has the wrong type"),
        ("rules.toml", 'letter = "middle"\nfirst', 'letter = "medium"\nfirst', "expected one of"),
        # an unknown key or name
        ("rules.toml", "[stops]\n", "[stops]\nshiny = true\n", "unknown key `shiny`"),
        ("rules.toml", "[card]", "[extras]\nx = 1\n\n[card]", "unknown section `extras`"),
        ("tables/follow_up_sets.csv", "4,ones,4,6", "4,threes,4,6", "not a kind in rules.toml"),
        ("tables/grades.csv", "1,4,3,3,fine", "1,4,3,3,meh", "has no [grade_steps.meh]"),
        (
            "tables/tier_bands.csv",
            "rm_from,rm_to,tiers",
            "rm_from,rm_to,tiers,x",
            "unknown columns",
        ),
        # a decision table that leaves a letter without a kind
        ("rules.toml", 'rm = [3, "up"]\nletter = "any"', 'rm = [3, 9]\nletter = "any"', "no kind"),
        # a missing required value
        ("rules.toml", "far_easier_load = 3\n", "", "`far_easier_load` is missing"),
        # a kind reading rows that are not a table's
        ("rules.toml", 'table_kind = "part"', 'table_kind = "ones"', "must name a kind sized by"),
        ("rules.toml", "reps_offset = -1", "reps_offset = -11", "must be from -10 to 10"),
        # a set count on a template slot that is not tier 3
        (
            "rules.toml",
            'names = ["press"]\nreps = 4',
            'names = ["press"]\nreps = 4\nsets = 2',
            "sets is for tier-3 slots only",
        ),
    ],
)
def test_each_fault_is_refused(path, old, new, expected):
    found = problems_of(edited(path, old, new))
    assert any(expected in problem for problem in found), found


def test_missing_files_and_empty_templates_are_refused(tmp_path):
    check = check_folder(tmp_path)
    assert not check.ok and check.problems == ["no rules.toml in the strength folder"]
    assert check.parts == [("The planner", "off: fix the problems above first")]
    write_templates(tmp_path)
    (tmp_path / RULES_FILE).write_text(files()[RULES_FILE], encoding="utf-8")
    found = check_folder(tmp_path).problems
    for spec in TABLES.values():
        if spec.required:
            assert f"tables/{spec.filename} has no rows yet" in found


def test_the_optional_warm_up_table(tmp_path):
    found = files()
    del found["tables/warm_ups.csv"]
    check = check_files(found)
    assert check.ok
    assert check.rules.ladders == {}
    assert dict(check.parts)["Warm-ups"] == "the rules file's plain ladder (judgement)"
    assert any("warm_ups.csv is absent" in note for note in check.notes)


def test_two_tables_that_disagree_are_noted_not_refused():
    check = check_files(edited("tables/follow_up_reps.csv", "8,part,3,5,7", "8,part,3,4,7"))
    assert check.ok
    assert any("differ for part at RM 8" in note for note in check.notes)


def test_templates_are_headers_only_and_never_overwrite(tmp_path):
    written = write_templates(tmp_path)
    assert len(written) == len(TABLES) + 1
    for spec in TABLES.values():
        text = (tmp_path / "tables" / spec.filename).read_text(encoding="utf-8")
        assert text == ",".join(spec.columns) + "\n"
    assert (tmp_path / LIFTS_FILE).read_text(encoding="utf-8") == ",".join(LIFT_COLUMNS) + "\n"
    (tmp_path / LIFTS_FILE).write_text("mine", encoding="utf-8")
    assert write_templates(tmp_path) == []
    assert (tmp_path / LIFTS_FILE).read_text(encoding="utf-8") == "mine"


def test_show_prints_each_table_as_typed(tmp_path):
    copy_folder(tmp_path / "s")
    text = show_tables(tmp_path / "s")
    assert "tables/tier_bands.csv:" in text
    assert re.search(r"^  10 +12 +2 3$", text, re.M)
    assert re.search(r"^  12[+] +part +5 +7$", text, re.M)
    empty = tmp_path / "e"
    write_templates(empty)
    assert "(no rows yet)" in show_tables(empty)


# --- lifts.csv --------------------------------------------------------------------------------


def lifts_text(*rows: str) -> str:
    return ",".join(LIFT_COLUMNS) + "\n" + "\n".join(rows) + "\n"


GOOD = "Lift A,1,X,1,2.5,lower,no,4,,,80,,"


def test_lifts_check():
    check = parse_lifts(lifts_text(GOOD), rules(), LIMITS)
    assert check.ok and check.lifts[0].rm_reps == 4 and check.lifts[0].lower
    assert parse_lifts(None, rules(), LIMITS).problems[0].startswith("no lifts.csv")


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ("Lift A,4,X,1,2.5,lower,no,4,,,80,,", "tier must be 1, 2 or 3"),
        ("Lift A,1,Q,1,2.5,lower,no,4,,,80,,", "session must be one of X, Y, Z"),
        ("Lift A,1,X,1,0,lower,no,4,,,80,,", "outside 0.25 to 50"),
        ("Lift A,1,X,1,2.5,legs,no,4,,,80,,", "region must be one of"),
        ("Lift A,1,X,1,2.5,lower,maybe,4,,,80,,", "bodyweight must be yes or no"),
        ("Lift A,1,X,1,2.5,lower,no,8,,,80,,", "not in a tier-1 band"),
        ("Lift A,3,X,1,2.5,lower,no,,12,9,,,", "the range must rise"),
        ("Lift A,1,X,1,2.5,lower,no,4,,,heavy,,", "is not a number"),
        ("Lift A,1,X,1,2.5,lower,no,4,,,80,,long", "not in tables/warm_ups.csv"),
    ],
)
def test_lifts_faults(row, expected):
    check = parse_lifts(lifts_text(row), rules(), LIMITS)
    assert not check.ok
    assert any(expected in p for p in check.problems), check.problems


def test_lifts_per_session_caps_and_duplicates():
    two = lifts_text(GOOD, "Lift B,1,X,2,2.5,upper,no,3,,,60,,")
    assert any(
        "2 tier-1 lifts; the cap is 1" in p for p in parse_lifts(two, rules(), LIMITS).problems
    )
    again = lifts_text(GOOD, "Lift A,2,Y,1,2.5,upper,no,8,,,60,,")
    assert any("listed twice" in p for p in parse_lifts(again, rules(), LIMITS).problems)


def test_a_tier_3_lift_may_have_its_own_set_count():
    own = "Lift C,3,X,3,1,other,no,,10,12,,,,2"
    check = parse_lifts(lifts_text(GOOD, own), rules(), LIMITS)
    assert check.ok, check.problems
    assert [x.sets for x in check.lifts] == [None, 2]
    # A file written before the column existed is still valid.
    old = ",".join(c for c in LIFT_COLUMNS if c != "sets") + "\n" + GOOD + "\n"
    assert parse_lifts(old, rules(), LIMITS).ok


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ("Lift C,1,X,1,2.5,lower,no,4,,,80,,,2", "sets is for tier-3 lifts only"),
        ("Lift C,3,X,3,1,other,no,,10,12,,,,0", "sets must be from 1 to 5"),
        ("Lift C,3,X,3,1,other,no,,10,12,,,,6", "sets must be from 1 to 5"),
        ("Lift C,3,X,3,1,other,no,,10,12,,,,two", "is not a whole number"),
    ],
)
def test_own_set_count_faults(row, expected):
    check = parse_lifts(lifts_text(row), rules(), LIMITS)
    assert any(expected in p for p in check.problems), check.problems
