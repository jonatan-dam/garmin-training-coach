"""M8: exercise list, tonnage by body region, TDEE and sets per muscle. All data is synthetic."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from coach.cli import main
from coach.features.daily import build_daily_load
from coach.features.exercises import (
    COLUMNS,
    FILE_COLUMNS,
    body_weight_on,
    body_weight_shares,
    exercise_issues,
    merge_reviewed,
    muscle_shares,
    primary_muscles,
    read_exercise_list,
    region_from_name,
    suggest,
    write_exercise_list,
)
from coach.features.sessions import SESSION_COLUMNS, build_session_load
from coach.features.strength import TONNAGE_SPLIT, workout_volume
from coach.journal.transform import build_sessions
from coach.storage import parquet_io
from coach.storage.parquet_io import read_parquet, write_parquet
from coach.transform.macrofactor import (
    build_muscle_sets,
    build_nutrition,
    build_workouts,
)
from coach.validate.checks import validate_nutrition
from tests.test_features import (
    CONFIG,
    activities,
    activity,
    fit_files,
    mf_set,
    mf_sets,
    mf_workouts,
    steady,
    typed,
    wellness,
)
from tests.test_macrofactor import EXPORT, NAME, _import, food_log, set_row, workout_log

SPLIT = list(TONNAGE_SPLIT.values())


def exercise_table(*rows: dict) -> pd.DataFrame:
    defaults = {
        "region": None,
        "calisthenics": False,
        "body_weight_share": None,
        "reviewed": True,
        "basis": "muscles",
    }
    return pd.DataFrame([defaults | r for r in rows], columns=FILE_COLUMNS).astype(COLUMNS)


def weights(*rows: tuple[str, float]) -> pd.DataFrame:
    dates = pd.to_datetime([d for d, _ in rows]).astype("datetime64[us]")
    return pd.DataFrame({"date": dates, "weight_kg": [w for _, w in rows]})


def lift(exercise, weight=100.0, reps=5.0, date="2026-03-10", set_type="standard", side=None, i=0):
    row = mf_set(date, set_type=set_type, weight=weight, reps=reps, side=side, index=i)
    return row | {"exercise": exercise}


# --- the superset tag in the name -----------------------------------------------------------


def test_tagged_and_untagged_rows_of_one_exercise_count_as_one(tmp_path):
    rows = [
        set_row(exercise="Squat"),
        set_row(exercise="Squat ∈ SS1"),
        set_row(exercise="Pull-Up ∈ C12"),
        set_row(exercise="45° Back Raise ∈ SS2"),
    ]
    path = workout_log(tmp_path / "w.csv", rows)
    workouts, sets, issues = build_workouts(path.read_bytes(), EXPORT)
    assert issues == []
    assert len(sets) == len(rows), "one row per CSV row, never merged"
    assert sets["exercise"].tolist() == ["Squat", "Squat", "Pull-Up", "45° Back Raise"]
    assert sets["group_tag"].tolist()[1:] == ["SS1", "C12", "SS2"]
    assert pd.isna(sets["group_tag"].iloc[0])
    assert workouts["exercises"].iloc[0] == 3


def test_removing_the_tag_does_not_change_d33_totals(tmp_path):
    rows = [set_row(exercise="Squat"), set_row(exercise="Squat ∈ SS1")]
    workouts, sets, _ = build_workouts(workout_log(tmp_path / "w.csv", rows).read_bytes(), EXPORT)
    volume = workout_volume(workouts, sets).iloc[0]
    assert volume["mf_working_sets"] == 2 and volume["mf_tonnage_kg"] == 1000


# --- suggestions from MacroFactor's sheets ---------------------------------------------------

DAYS = pd.date_range("2026-01-05", periods=6, freq="7D")


def volume_sheet(**lifts) -> pd.DataFrame:
    """`Exercises - Total Volume`: `<exercise> (kg)` columns, blank when not done that date."""
    frame = {"Date": list(DAYS.to_pydatetime())}
    frame |= {f"{name} (kg)": values for name, values in lifts.items()}
    return pd.DataFrame(frame, dtype=object)


def muscle_sheet(volume: pd.DataFrame, shares: dict[str, dict[str, float]]) -> pd.DataFrame:
    """`Muscle Groups - Volume` as MacroFactor builds it: volume × 1 primary, × 0.5 secondary."""
    body = volume.drop(columns="Date").apply(pd.to_numeric).fillna(0.0)
    out = {"Date": volume["Date"]}
    for muscle, parts in shares.items():
        out[f"{muscle} (kg)"] = sum(body[f"{name} (kg)"] * s for name, s in parts.items())
    return pd.DataFrame(out, dtype=object)


VOLUME = volume_sheet(
    Squat=[3000.0, None, 3200.0, 3100.0, None, 3300.0],
    Bench=[1500.0, 1600.0, None, 1650.0, 1700.0, None],
    Row=[None, 1200.0, 1250.0, None, 1300.0, 1350.0],
)
MUSCLES = muscle_sheet(
    VOLUME,
    {
        "Quads": {"Squat": 1.0},
        "Glutes": {"Squat": 0.5},
        "Chest": {"Bench": 1.0},
        "Triceps": {"Bench": 0.5},
        "Upper Back": {"Row": 1.0},
        "Biceps": {"Row": 0.5},
    },
)


def test_the_map_is_recovered_with_known_primary_and_secondary_muscles():
    shares = muscle_shares(VOLUME, MUSCLES)
    assert shares.loc["Squat", "Quads"] == pytest.approx(1.0)
    assert shares.loc["Squat", "Glutes"] == pytest.approx(0.5)
    assert shares.loc["Bench", "Biceps"] == pytest.approx(0.0, abs=1e-9)
    assert primary_muscles(shares.loc["Squat"]) == ["Quads"]
    assert primary_muscles(shares.loc["Row"]) == ["Upper Back"]


def test_lifts_always_done_together_are_unclear_not_guessed():
    together = volume_sheet(
        Press=[100.0, 200.0, 300.0, None, None, None],
        Fly=[100.0, 200.0, 300.0, None, None, None],
        Dip=[None, None, None, 100.0, 200.0, 300.0],
    )
    muscles = muscle_sheet(together, {"Chest": {"Press": 1.0, "Dip": 1.0}, "Delts": {"Fly": 1.0}})
    shares = muscle_shares(together, muscles)
    assert primary_muscles(shares.loc["Press"]) is None
    assert primary_muscles(shares.loc["Fly"]) is None
    assert primary_muscles(shares.loc["Dip"]) == ["Chest"]


def test_suggestions_use_muscles_then_stated_custom_then_names():
    sets = mf_sets(
        *[lift(name) for name in ("Squat", "Bench", "Row")],
        lift("Band Curl", weight=0.0),  # custom: stated below, and all sets at weight 0
        lift("Leg Press"),  # not in the sheets: its name decides
        lift("Mystery Move"),  # nothing to go on
    )
    custom = pd.DataFrame(
        {
            "Name": ["Band Curl", "Unused"],
            "Primary Muscle Groups": ["Biceps, Forearms", "Quads"],
            "Body Weight Contribution": [50.0, 0.0],
        },
        dtype=object,
    )
    table = suggest(sets, VOLUME, MUSCLES, custom, None).set_index("exercise")
    assert table.loc["Squat", "region"] == "lower" and table.loc["Squat", "basis"] == "muscles"
    assert table.loc["Bench", "region"] == "upper"
    assert (
        table.loc["Band Curl", "region"] == "upper" and table.loc["Band Curl", "basis"] == "custom"
    )
    assert table.loc["Band Curl", "body_weight_share"] == 0.5
    assert table.loc["Band Curl", "calisthenics"], "every set at weight 0"
    assert table.loc["Leg Press", "region"] == "lower" and table.loc["Leg Press", "basis"] == "name"
    assert pd.isna(table.loc["Mystery Move", "region"]) and pd.isna(
        table.loc["Mystery Move", "basis"]
    )
    assert not table["reviewed"].any()
    assert "Unused" not in table.index, "only lifts actually logged are listed"


@pytest.mark.parametrize(
    ("name", "region"),
    [
        ("Back Squat", "lower"),
        ("Leg Press", "lower"),
        ("Leg Curl", "lower"),
        ("Romanian Deadlift", "lower"),
        ("Standing Calf Raise", "lower"),
        ("Bench Press", "upper"),
        ("Overhead Press", "upper"),
        ("Lateral Raise", "upper"),
        ("Pull-Up", "upper"),
        ("Triceps Extension", "upper"),
        ("Hanging Leg Raise", "other"),
        ("Cable Crunch", "other"),
        ("45° Back Extension", "other"),
        ("Mystery Move", None),
    ],
)
def test_name_rules(name, region):
    assert region_from_name(name) == region


def test_body_weight_share_is_recovered_from_the_volume_sheet():
    # 20 pull-ups at 80 kg body weight and share 0.9: volume = 0.9 × 80 × 20 = 1440, logged 0.
    # Squat as logged: volume = 100 × 5 = 500, so no share.
    sets = mf_sets(
        lift("Pull-Up", weight=0.0, reps=20.0, date="2026-01-05"),
        lift("Squat", weight=100.0, reps=5.0, date="2026-01-05"),
    )
    volume = pd.DataFrame(
        {"Date": [pd.Timestamp("2026-01-05")], "Pull-Up (kg)": [1440.0], "Squat (kg)": [500.0]},
        dtype=object,
    )
    shares = body_weight_shares(sets, volume, weights(("2026-01-01", 80.0)))
    assert shares["Pull-Up"] == pytest.approx(0.9)
    assert "Squat" not in shares


def test_body_weight_comes_from_the_most_recent_weigh_in_within_14_days():
    known = weights(("2026-01-01", 80.0), ("2026-01-10", 82.0))
    dates = pd.Series(pd.to_datetime(["2026-01-09", "2026-01-24", "2026-01-25"]))
    found = body_weight_on(dates, known)
    assert found[0] == 80.0 and found[1] == 82.0, "14 days old still counts"
    assert pd.isna(found[2]), "15 days old does not"


# --- the list on disk ------------------------------------------------------------------------


def test_reviewed_rows_are_never_overwritten_and_new_lifts_are_added():
    existing = exercise_table(
        {"exercise": "Squat", "region": "other", "reviewed": True, "basis": "name"},
        {"exercise": "Bench", "region": "lower", "reviewed": False, "basis": "name"},
        {"exercise": "Old Lift", "region": "upper", "reviewed": True},
    )
    suggested = exercise_table(
        {"exercise": "Squat", "region": "lower", "reviewed": False},
        {"exercise": "Bench", "region": "upper", "reviewed": False},
        {"exercise": "Row", "region": "upper", "reviewed": False},
    )
    table = merge_reviewed(suggested, existing).set_index("exercise")
    assert table.loc["Squat", "region"] == "other", "reviewed: kept"
    assert table.loc["Bench", "region"] == "upper", "not reviewed: refreshed"
    assert table.loc["Row", "region"] == "upper", "new: added"
    assert table.loc["Old Lift", "region"] == "upper", "no longer exported: kept"
    assert len(table) == 4


def test_the_list_round_trips_through_its_file(tmp_path):
    path = tmp_path / "list.csv"
    table = exercise_table(
        {"exercise": "45° Dip", "region": "upper", "calisthenics": True, "body_weight_share": 0.85},
        {"exercise": "Mystery", "reviewed": False, "basis": None},
    )
    write_exercise_list(table, path)
    back, issues = read_exercise_list(path)
    assert issues == []
    pd.testing.assert_frame_equal(back, table)
    assert path.read_bytes().startswith(b"\xef\xbb\xbf"), "BOM, so Excel reads the ° correctly"


def test_a_file_saved_by_excel_with_semicolons_and_decimal_commas_is_read(tmp_path):
    path = tmp_path / "list.csv"
    path.write_text(
        "exercise;region;calisthenics;body_weight_share;reviewed\nDip;upper;yes;0,85;yes\n",
        encoding="utf-8-sig",
    )
    table, issues = read_exercise_list(path)
    assert issues == [] and table["body_weight_share"].iloc[0] == 0.85
    assert table["calisthenics"].iloc[0] and table["reviewed"].iloc[0]


def test_bad_cells_are_reported_and_a_bad_file_is_ignored(tmp_path):
    path = tmp_path / "list.csv"
    path.write_text(
        "exercise,region,calisthenics,body_weight_share,reviewed\n"
        "Squat,legs,no,,no\n"
        "Bench,upper,maybe,,no\n"
        "Dip,upper,yes,lots,no\n"
        "Dip,upper,yes,0.9,no\n",
        encoding="utf-8",
    )
    table, issues = read_exercise_list(path)
    assert [i["key"] for i in issues] == ["2", "3", "4", "5"]
    assert all(i["check"] == "invalid_row" for i in issues)
    table = table.set_index("exercise")
    assert pd.isna(table.loc["Squat", "region"])
    assert table.loc["Dip", "body_weight_share"] == 0.9, "the last row of a duplicate is used"

    path.write_text("exercise,region\nSquat,lower\n", encoding="utf-8")
    table, issues = read_exercise_list(path)
    assert table is None and issues[0]["check"] == "missing_column"
    assert read_exercise_list(tmp_path / "absent.csv") == (None, [])


# --- tonnage (D50) ---------------------------------------------------------------------------

LIST = exercise_table(
    {
        "exercise": "Squat",
        "region": "lower",
        "body_weight_share": 0.7,
    },  # credited, not calisthenics
    {"exercise": "Bench", "region": "upper"},
    {"exercise": "Plank", "region": "other"},
    {"exercise": "Pull-Up", "region": "upper", "calisthenics": True, "body_weight_share": 0.9},
    {"exercise": "Dip", "region": "upper", "calisthenics": True},  # no share: as logged
    {"exercise": "Mystery", "reviewed": False, "basis": None},
)
BODY_WEIGHT = weights(("2026-03-01", 80.0))


def volume_of(*rows, exercises=LIST, daily_weight=BODY_WEIGHT):
    return workout_volume(mf_workouts("2026-03-10"), mf_sets(*rows), exercises, daily_weight).iloc[
        0
    ]


def test_calisthenics_count_body_weight_at_weight_0_and_with_added_weight():
    v = volume_of(
        lift("Pull-Up", weight=0.0, reps=10.0, i=0),  # (0 + 0.9 × 80) × 10 = 720
        lift("Pull-Up", weight=20.0, reps=5.0, i=1),  # (20 + 0.9 × 80) × 5 = 460
    )
    assert v["mf_tonnage_kg"] == pytest.approx(1180)
    assert v["mf_tonnage_upper_kg"] == pytest.approx(1180)
    assert v["mf_tonnage_logged_kg"] == 100, "always weight × reps as logged"
    assert v["mf_bodyweight_sets"] == 1


def test_a_credited_lift_that_is_not_calisthenics_stays_as_logged():
    v = volume_of(lift("Squat", weight=100.0, reps=5.0))
    assert v["mf_tonnage_kg"] == 500 == v["mf_tonnage_lower_kg"] == v["mf_tonnage_logged_kg"]


def test_calisthenics_without_a_share_stay_as_logged():
    assert volume_of(lift("Dip", weight=10.0, reps=10.0))["mf_tonnage_kg"] == 100


def test_no_weigh_in_within_14_days_stays_as_logged_and_is_reported():
    rows = [lift("Pull-Up", weight=20.0, reps=5.0)]
    old = weights(("2026-02-23", 80.0))  # 15 days before
    assert volume_of(*rows, daily_weight=old)["mf_tonnage_kg"] == 100
    found = exercise_issues(mf_sets(*rows), LIST, old)
    assert [(i["check"], i["key"]) for i in found] == [("no_body_weight", "2026-03-10/Pull-Up")]
    assert exercise_issues(mf_sets(*rows), LIST, BODY_WEIGHT) == []


def test_lower_upper_other_unmapped_add_up_to_the_total():
    v = volume_of(
        lift("Squat", weight=100.0, reps=5.0, i=0),  # lower 500
        lift("Squat", weight=60.0, reps=5.0, set_type="warm_up", i=1),  # warm-up: excluded
        lift("Bench", weight=50.0, reps=10.0, side="L", i=2),  # upper 500, half a set
        lift("Bench", weight=50.0, reps=10.0, side="R", i=3),  # upper 500, half a set
        lift("Plank", weight=0.0, reps=1.0, i=4),  # other 0
        lift("Pull-Up", weight=0.0, reps=10.0, i=5),  # upper 720
        lift("Mystery", weight=30.0, reps=10.0, i=6),  # placed nowhere: unmapped 300
        lift("Unseen Curl", weight=10.0, reps=10.0, i=7),  # new, from its name: upper 100
    )
    assert v["mf_tonnage_lower_kg"] == 500
    assert v["mf_tonnage_upper_kg"] == pytest.approx(1820)
    assert v["mf_tonnage_other_kg"] == 0
    assert v["mf_tonnage_unmapped_kg"] == 300
    assert v[SPLIT].sum() == pytest.approx(v["mf_tonnage_kg"]) and v["mf_tonnage_kg"] == 2620
    assert v["mf_tonnage_logged_kg"] == 1900
    assert v["mf_working_sets"] == 6, "the L/R pair is one set, the warm-up none"


def test_without_a_list_tonnage_is_as_logged_and_the_split_is_null():
    v = volume_of(lift("Pull-Up", weight=20.0, reps=5.0), exercises=None)
    assert v["mf_tonnage_kg"] == 100 == v["mf_tonnage_logged_kg"]
    assert v[SPLIT].isna().all()


def test_a_workout_with_no_working_sets_has_zero_split_with_a_list():
    v = volume_of(lift("Squat", set_type="warm_up"))
    assert v["mf_tonnage_kg"] == 0 and (v[SPLIT] == 0).all()


def test_new_and_unplaced_lifts_are_reported_not_dropped():
    sets = mf_sets(lift("Unseen Curl", i=0), lift("Mystery", i=1), lift("Bench", i=2))
    found = {i["key"]: i for i in exercise_issues(sets, LIST, BODY_WEIGHT)}
    assert set(found) == {"Unseen Curl", "Mystery"}
    assert {i["check"] for i in found.values()} == {"unreviewed_exercise"}
    assert "counted as upper from its name" in found["Unseen Curl"]["detail"]
    assert "counted as unmapped" in found["Mystery"]["detail"]
    assert exercise_issues(sets, None, BODY_WEIGHT) == [], "no list, nothing to review yet"


def _sessions(sets, exercises=LIST):
    """A matched Garmin strength session on 2026-03-10, plus a run the same day."""
    return build_session_load(
        activities(activity(1, "strength_training"), activity(2, "running", "2026-03-10 18:00")),
        fit_files([1, 2]),
        pd.concat([steady(1), steady(2, "2026-03-10 18:00")], ignore_index=True),
        wellness("2026-03-01", 12),
        mf_workouts("2026-03-10"),
        sets,
        build_sessions([]),
        CONFIG,
        exercises,
        BODY_WEIGHT,
    )


def test_the_split_reaches_sessions_and_days_and_adds_up():
    sets = mf_sets(lift("Squat", i=0), lift("Bench", weight=50.0, i=1), lift("Mystery", i=2))
    sessions, _ = _sessions(sets)
    assert set(SPLIT) <= set(SESSION_COLUMNS)
    row = sessions[sessions["activity_type"] == "strength_training"].iloc[0]
    assert row["mf_tonnage_lower_kg"] == 500 and row["mf_tonnage_upper_kg"] == 250
    assert row["mf_tonnage_unmapped_kg"] == 500 and row["mf_tonnage_kg"] == 1250
    run = sessions[sessions["activity_type"] == "running"].iloc[0]
    assert pd.isna(run["mf_tonnage_kg"]) and pd.isna(run["mf_tonnage_lower_kg"])

    daily = build_daily_load(sessions, wellness("2026-03-01", 12)).set_index("date")
    day = daily.loc[pd.Timestamp("2026-03-10")]
    assert day["strength_tonnage_kg"] == 1250 == day["strength_tonnage_logged_kg"]
    parts = ["lower", "upper", "other", "unmapped"]
    assert sum(day[f"strength_tonnage_{p}_kg"] for p in parts) == 1250
    rest = daily.loc[pd.Timestamp("2026-03-11")]
    assert rest["strength_tonnage_lower_kg"] == 0, "rest day with a list: a real 0"


def test_without_a_list_the_daily_split_is_unknown_on_every_date():
    sessions, _ = _sessions(mf_sets(lift("Squat")), exercises=None)
    daily = build_daily_load(sessions, wellness("2026-03-01", 12)).set_index("date")
    assert daily["strength_tonnage_lower_kg"].isna().all()
    assert daily.loc[pd.Timestamp("2026-03-10"), "strength_tonnage_kg"] == 500
    assert daily.loc[pd.Timestamp("2026-03-11"), "strength_tonnage_logged_kg"] == 0


def test_a_garmin_only_session_has_unknown_volume_not_zero():
    sessions = build_session_load(
        activities(activity(1, "strength_training")),
        fit_files([1]),
        steady(1),
        wellness("2026-03-01", 12),
        mf_workouts(),
        mf_sets(),
        build_sessions([]),
        CONFIG,
        LIST,
        BODY_WEIGHT,
    )[0]
    assert sessions[["mf_tonnage_kg", *SPLIT]].iloc[0].isna().all()


# --- commands --------------------------------------------------------------------------------


def _exports(tmp_path):
    xlsx = food_log(tmp_path / f"{NAME}.xlsx", macros=[("2026-10-01", 2500, 80, 300, 150)])
    rows = [set_row(exercise="Squat ∈ SS1"), set_row(exercise="Pull-Up", **{"Weight (kg)": "0.0"})]
    return xlsx, workout_log(tmp_path / f"{NAME}.csv", rows)


def test_coach_exercises_writes_the_list_and_keeps_reviewed_rows(
    settings, tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr("coach.cli.load_settings", lambda: settings)
    _import(settings, *_exports(tmp_path))
    assert main(["exercises"]) == 0
    out = capsys.readouterr().out
    assert "2 lifts" in out and "coach rebuild" in out
    assert "Squat" not in out, "names stay in the file"
    table, issues = read_exercise_list(settings.exercise_regions_path)
    assert issues == [] and table["exercise"].tolist() == ["Pull-Up", "Squat"]
    assert table.set_index("exercise").loc["Pull-Up", "calisthenics"]

    table.loc[table["exercise"] == "Squat", ["region", "reviewed"]] = ["other", True]
    write_exercise_list(table, settings.exercise_regions_path)
    assert main(["exercises"]) == 0
    table, _ = read_exercise_list(settings.exercise_regions_path)
    assert table.set_index("exercise").loc["Squat", "region"] == "other"


def test_coach_exercises_needs_a_workout_log(settings, monkeypatch, capsys):
    monkeypatch.setattr("coach.cli.load_settings", lambda: settings)
    assert main(["exercises"]) == 1
    assert "coach import-macrofactor" in capsys.readouterr().err


def test_a_rebuild_applies_the_list_and_reproduces_identical_parquet(settings, tmp_path):
    from coach.pipeline import rebuild, rebuild_features
    from coach.storage.catalog import Catalog

    xlsx, csv = _exports(tmp_path)
    _import(settings, xlsx, csv)
    without = read_parquet(settings.processed_dir / "mf_sets.parquet")
    assert without["exercise"].tolist() == ["Squat", "Pull-Up"]
    write_exercise_list(
        exercise_table(
            {"exercise": "Squat", "region": "lower"},
            {"exercise": "Pull-Up", "region": "upper"},
        ),
        settings.exercise_regions_path,
    )
    with Catalog(settings.catalog_path) as catalog:
        rebuild(settings, catalog)
        first = {p.name: p.read_bytes() for p in settings.processed_dir.glob("*.parquet")}
        rebuild(settings, catalog)
    second = {p.name: p.read_bytes() for p in settings.processed_dir.glob("*.parquet")}
    assert first == second
    rebuild_features(settings)  # the same inputs, from Parquet (after a journal sync)
    sessions = read_parquet(settings.processed_dir / "session_load.parquet")
    assert sessions["mf_tonnage_lower_kg"].sum() == 500


# --- TDEE (D51) and sets per muscle (D50) ---------------------------------------------------


def _nutrition(tmp_path: Path, **kwargs):
    path = food_log(tmp_path / "a.xlsx", **kwargs)
    return build_nutrition(path.read_bytes(), EXPORT)


def test_expenditure_is_joined_only_on_days_up_to_the_last_logged_day(tmp_path):
    daily, _, issues = _nutrition(
        tmp_path,
        macros=[("2026-10-01", 2500, 80, 300, 150), ("2026-10-03", 2400, 80, 280, 150)],
        expenditure=[
            ("2026-10-01", 3000.0),
            ("2026-10-02", 3010.0),
            ("2026-10-03", 3020.0),
            ("2026-10-04", 3030.0),  # past the last logged day
        ],
    )
    assert issues == []
    assert daily["date"].dt.strftime("%m-%d").tolist() == ["10-01", "10-02", "10-03"]
    assert daily["expenditure_kcal"].tolist() == [3000.0, 3010.0, 3020.0]


def test_a_missing_expenditure_sheet_warns_and_everything_else_works(settings, tmp_path):
    xlsx = food_log(
        tmp_path / f"{NAME}.xlsx",
        macros=[("2026-10-01", 2500, 80, 300, 150)],
        sheets=("Calories & Macros",),
    )
    stats, result = _import(settings, xlsx)
    assert any("'Expenditure' not found" in w for w in stats.warnings)
    assert any("'Muscle Groups - Sets' not found" in w for w in stats.warnings)
    daily = result.macrofactor.daily_nutrition
    assert daily["calories_kcal"].tolist() == [2500] and daily["expenditure_kcal"].isna().all()
    assert result.macrofactor.muscle_sets.empty
    assert (settings.processed_dir / "mf_muscle_sets.parquet").exists()


def test_expenditure_outside_the_plausible_range_is_flagged(tmp_path):
    daily, _, _ = _nutrition(
        tmp_path,
        macros=[("2026-10-01", 2500, 80, 300, 150), ("2026-10-02", 2500, 80, 300, 150)],
        expenditure=[("2026-10-01", 900.0), ("2026-10-02", 7100.0)],
    )
    found = {(i["check"], i["key"]) for i in validate_nutrition(daily)}
    assert found == {("implausible", "2026-10-01"), ("implausible", "2026-10-02")}


def test_expenditure_is_in_no_model_feature_table():
    assert "expenditure_kcal" not in SESSION_COLUMNS
    sessions = typed([], SESSION_COLUMNS)
    assert not any(
        "expenditure" in c for c in build_daily_load(sessions, wellness("2026-03-01", 1))
    )


def test_muscle_sets_keep_fractions_and_blank_cells_have_no_row(tmp_path):
    path = food_log(
        tmp_path / "a.xlsx",
        muscle_sets=[("2026-10-01", 3.5, None), ("2026-10-03", None, 2.0)],
    )
    with pd.ExcelFile(path, engine="openpyxl") as book:
        sheets = {"Muscle Groups - Sets": pd.read_excel(book, "Muscle Groups - Sets", dtype=object)}
    long = build_muscle_sets(sheets, EXPORT)
    assert long["muscle"].tolist() == ["Chest", "Quads"]
    assert long["sets"].tolist() == [3.5, 2.0], "half sets for secondary muscles survive"
    assert (long["export_ts"] == pd.Timestamp(EXPORT)).all()
    assert build_muscle_sets({}, EXPORT).empty


# --- collision fix ---------------------------------------------------------------------------


def _busy_replace(fail_times: list[int]):
    original = Path.replace

    def replace(self, target):
        fail_times[0] -= 1
        if fail_times[0] >= 0:
            raise PermissionError("in use")
        return original(self, target)

    return replace


def test_write_parquet_waits_for_a_reader(tmp_path, monkeypatch):
    monkeypatch.setattr(parquet_io, "REPLACE_DELAY_S", 0.0)
    monkeypatch.setattr(Path, "replace", _busy_replace([3]))
    path = tmp_path / "t.parquet"
    write_parquet(pd.DataFrame({"a": [1]}), path)
    assert read_parquet(path)["a"].tolist() == [1]


def test_write_parquet_gives_up_after_a_few_seconds_and_raises(tmp_path, monkeypatch):
    waits: list[float] = []
    monkeypatch.setattr(Path, "replace", _busy_replace([10**6]))
    with pytest.raises(PermissionError):
        parquet_io.replace_with_retry(tmp_path / "a", tmp_path / "b", sleep=waits.append)
    assert len(waits) == parquet_io.REPLACE_ATTEMPTS - 1
    assert 3 <= float(np.sum(waits)) <= 10, "a few seconds in total"
