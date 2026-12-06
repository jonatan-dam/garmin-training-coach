"""MacroFactor import and tables. All exports here are synthetic, shaped from the Step 0
headers (roadmap, "MacroFactor export findings (2026-10-30)")."""

from __future__ import annotations

import json
import shutil
from datetime import date, datetime
from pathlib import Path

import openpyxl
import pandas as pd
import pytest

from coach.cli import main
from coach.config import REPO_ROOT
from coach.ingest.garmin_api.endpoints import WEIGHT
from coach.ingest.garmin_api.fetch import utc_now_iso
from coach.ingest.macrofactor import FOOD_LOG, SOURCE, WORKOUT_COLUMNS, WORKOUTS, export_time
from coach.ingest.macrofactor.importer import import_exports
from coach.pipeline import rebuild, summarize
from coach.storage.catalog import Catalog
from coach.storage.raw_store import RawStore
from coach.transform.macrofactor import build_nutrition, build_workouts
from coach.transform.weight import build_body_weight, build_daily_body_weight
from coach.validate.checks import validate_body_weight, validate_nutrition
from tests.conftest import FakeGarmin

MACROS_HEADER = ["Date", "Calories (kcal)", "Fat (g)", "Carbs (g)", "Protein (g)"]
EXPORT = datetime(2026, 10, 30, 22, 16, 51)
NAME = "MacroFactor-20261030221651"


def _day(text: str) -> datetime:
    return datetime.fromisoformat(text)


def food_log(
    path: Path,
    macros: list[tuple] = (),
    alcohol: list[tuple] = (),
    weights: list[tuple] = (),
    partial: list[tuple] = (),
    fasting: list[tuple] = (),
    expenditure: list[tuple] = (),
    muscle_sets: list[tuple] = (),
    sheets: tuple[str, ...] = (
        "Calories & Macros",
        "Micronutrients",
        "Scale Weight",
        "Partial Logging",
        "Fasting",
        "Expenditure",
        "Muscle Groups - Sets",
    ),
    alcohol_header: str = "Alcohol (g)",
) -> Path:
    """A food-log workbook; Partial Logging and Fasting dates are `dd/mm/yyyy` text."""
    workbook = openpyxl.Workbook()
    workbook.remove(workbook.active)
    content = {
        "Calories & Macros": (MACROS_HEADER, [(_day(d), *v) for d, *v in macros]),
        "Micronutrients": (
            ["Date", "Sodium (mg)", alcohol_header],
            [(_day(d), 2000.0, a) for d, a in alcohol],
        ),
        "Scale Weight": (
            ["Date", "Weight (kg)", "Fat Percent"],
            [(_day(d), *v) for d, *v in weights],
        ),
        "Partial Logging": (["Date", "Partial Logging"], list(partial)),
        "Fasting": (["Date", "Fasting"], list(fasting)),
        "Expenditure": (["Date", "Expenditure"], [(_day(d), kcal) for d, kcal in expenditure]),
        "Muscle Groups - Sets": (
            ["Date", "Chest (sets)", "Quads (sets)"],
            [(_day(d), *values) for d, *values in muscle_sets],
        ),
    }
    workbook.create_sheet("User Profile").append(["Name", "Email"])
    for sheet in sheets:
        header, rows = content[sheet]
        ws = workbook.create_sheet(sheet)
        ws.append(header)
        for row in rows:
            ws.append(row)
    workbook.save(path)
    return path


def workout_log(path: Path, rows: list[dict], columns=WORKOUT_COLUMNS) -> Path:
    """A workout CSV as MacroFactor writes it: UTF-8 with BOM, quoted header, blanks empty."""
    lines = [",".join(f'"{c}"' for c in columns)]
    for row in rows:
        lines.append(",".join(str(row.get(c, "")) for c in columns))
    path.write_bytes(("\n".join(lines) + "\n").encode("utf-8-sig"))
    return path


def set_row(day="2026-10-01", exercise="Squat", set_type="Standard Set", **values) -> dict:
    row = {"Date": day, "Workout Duration": 2700, "Workout": "Legs", "Exercise": exercise}
    row |= {"Set Type": set_type, "Weight (kg)": "100.0", "Reps": "5.0", "RIR": "2"}
    return row | values


def _import(settings, *paths: Path):
    with Catalog(settings.catalog_path) as catalog:
        stats = import_exports(list(paths), RawStore(settings.raw_dir), catalog, utc_now_iso)
        result = rebuild(settings, catalog)
    return stats, result


def _by_date(df: pd.DataFrame) -> pd.DataFrame:
    return df.set_index(df["date"].dt.strftime("%Y-%m-%d"))


# --- Import --------------------------------------------------------------------------------


def test_export_time_from_file_name():
    assert export_time("MacroFactor-20261030221651.xlsx") == EXPORT
    assert export_time("MacroFactor-20261030221651.csv") == EXPORT
    assert export_time("MacroFactor-export.xlsx") is None
    assert export_time("Daily check-in(1-1).xlsx") is None


def test_import_stores_files_unchanged_and_once(settings, tmp_path):
    xlsx = food_log(tmp_path / f"{NAME}.xlsx", macros=[("2026-10-01", 2500, 80, 300, 150)])
    csv = workout_log(tmp_path / f"{NAME}.csv", [set_row()])
    stats, _ = _import(settings, xlsx, csv)
    assert sorted(stats.imported) == [f"{NAME}.csv", f"{NAME}.xlsx"] and not stats.warnings

    stored = {p.suffix: p.read_bytes() for p in (settings.raw_dir / SOURCE).rglob("*.*")}
    assert stored == {".xlsx": xlsx.read_bytes(), ".csv": csv.read_bytes()}
    with Catalog(settings.catalog_path) as catalog:
        (food,) = catalog.fetches(SOURCE, FOOD_LOG)
        (log,) = catalog.fetches(SOURCE, WORKOUTS)
    assert food.params["export_ts"] == EXPORT.isoformat() and log.params["filename"] == csv.name
    assert "User Profile" not in food.params["sheets"]
    assert "Calories & Macros" in food.params["sheets"]

    again, _ = _import(settings, tmp_path)  # a folder: the same two files are found
    assert again.imported == [] and len(again.already_imported) == 2


def test_import_rejects_files_that_are_not_exports(settings, tmp_path):
    other = food_log(tmp_path / "Daily check-in.xlsx")
    not_a_workbook = tmp_path / f"{NAME}.xlsx"
    not_a_workbook.write_bytes(b"not a zip")
    unrelated_csv = tmp_path / "MacroFactor-20261030221723.csv"
    unrelated_csv.write_text("a,b\n1,2\n", encoding="utf-8")
    stats, _ = _import(settings, other, not_a_workbook, unrelated_csv)
    assert stats.imported == [] and len(stats.rejected) == 3
    assert not (settings.raw_dir / SOURCE).exists()


def test_missing_sheet_or_column_is_a_warning_not_a_failure(settings, tmp_path):
    xlsx = food_log(
        tmp_path / f"{NAME}.xlsx",
        weights=[("2026-10-01", 80.0, None)],
        sheets=("Scale Weight",),
    )
    columns = tuple(c for c in WORKOUT_COLUMNS if c != "RIR")
    csv = workout_log(tmp_path / f"{NAME}.csv", [set_row()], columns=columns)
    stats, result = _import(settings, xlsx, csv)
    assert len(stats.imported) == 2
    assert any("'Calories & Macros' not found" in w for w in stats.warnings)
    assert any("RIR" in w for w in stats.warnings)
    assert result.macrofactor.daily_nutrition.empty
    assert len(result.body_weight) == 1
    assert result.macrofactor.sets["rir"].isna().all()


# --- daily_nutrition (D15) -----------------------------------------------------------------


def _nutrition(**kwargs) -> pd.DataFrame:
    path = food_log(kwargs.pop("path"), **kwargs)
    daily, _scale, issues = build_nutrition(path.read_bytes(), EXPORT)
    assert issues == []
    return _by_date(daily)


def test_every_completeness_status(tmp_path):
    daily = _nutrition(
        path=tmp_path / "a.xlsx",
        macros=[
            ("2026-10-01", 2500, 80, 300, 150),  # complete
            ("2026-10-02", 1200, 40, 100, 80),  # partial
            ("2026-10-03", 0, 0, 0, 0),  # fasting
            ("2026-10-04", 0, 0, 0, 0),  # unlogged: all zero without the flag
            # 2026-10-05 absent: unlogged
            ("2026-10-06", 2000, 0, 0, 0),  # calories only
        ],
        partial=[("02/10/2026", "Yes"), ("03/10/2026", "No")],
        fasting=[("03/10/2026", "Yes"), ("02/10/2026", "No")],
    )
    assert list(daily.index) == [f"2026-10-0{d}" for d in range(1, 7)]
    assert list(daily["log_status"]) == [
        "complete",
        "partial",
        "fasting",
        "missing",
        "missing",
        "complete",
    ]
    assert daily.loc["2026-10-03", "calories_kcal"] == 0 and daily.loc["2026-10-03", "fat_g"] == 0
    assert daily.loc[["2026-10-04", "2026-10-05"], "calories_kcal"].isna().all()
    assert daily.loc[["2026-10-04", "2026-10-05"], "protein_g"].isna().all()
    calories_only = daily.loc["2026-10-06"]
    assert calories_only["calories_kcal"] == 2000 and not calories_only["macros_logged"]
    assert pd.isna(calories_only["protein_g"]) and not calories_only["macros_complete"]
    assert pd.isna(calories_only["kcal_unexplained"])
    fasting = daily["fasting"]
    assert pd.isna(fasting["2026-10-01"]) and fasting["2026-10-03"] and not fasting["2026-10-02"]
    assert daily.loc["2026-10-03", "macros_complete"]
    assert (daily["export_ts"] == pd.Timestamp(EXPORT)).all()


def test_quick_added_calories_make_macros_a_lower_bound(tmp_path):
    daily = _nutrition(
        path=tmp_path / "a.xlsx",
        macros=[
            ("2026-10-01", 2000, 50, 200, 150),  # 4·150 + 4·200 + 9·50 = 1850: gap 7.5 %
            ("2026-10-02", 2500, 50, 200, 150),  # gap 650 kcal = 26 %
            ("2026-10-03", 2000, 50, 180, 150),  # 1770 + 7·30 alcohol = 1980
        ],
        alcohol=[("2026-10-01", None), ("2026-10-03", 30.0)],
    )
    assert daily.loc["2026-10-01", "kcal_unexplained"] == 150
    assert daily.loc["2026-10-01", "macros_complete"]
    assert daily.loc["2026-10-02", "kcal_unexplained"] == 650
    assert not daily.loc["2026-10-02", "macros_complete"]
    assert daily.loc["2026-10-02", "protein_g"] == 150  # kept: a lower bound, not removed
    assert daily.loc["2026-10-03", "kcal_unexplained"] == 20


def test_blank_cell_is_null_and_zero_stays_zero(tmp_path):
    daily = _nutrition(
        path=tmp_path / "a.xlsx",
        macros=[("2026-10-01", 1800, 0, 250, 200), ("2026-10-02", 2000, None, 250, 200)],
    )
    assert daily.loc["2026-10-01", "fat_g"] == 0
    assert daily.loc["2026-10-01", "log_status"] == "complete"
    assert pd.isna(daily.loc["2026-10-02", "fat_g"])
    assert pd.isna(daily.loc["2026-10-02", "kcal_unexplained"])
    assert pd.isna(daily.loc["2026-10-02", "macros_complete"])


def test_unreadable_flag_dates_and_values_are_reported(tmp_path):
    path = food_log(
        tmp_path / "a.xlsx",
        macros=[("2026-10-01", 2500, 80, 300, 150)],
        fasting=[("someday", "Yes"), ("01/10/2026", "Maybe")],
    )
    daily, _, issues = build_nutrition(path.read_bytes(), EXPORT)
    assert {i["check"] for i in issues} == {"unreadable_date", "unexpected_value"}
    assert daily["log_status"].tolist() == ["complete"]


def test_latest_export_wins_and_older_stays_raw(settings, tmp_path):
    old = food_log(
        tmp_path / "MacroFactor-20261001080000.xlsx",
        macros=[("2026-09-30", 2500, 80, 300, 150)],
    )
    new = food_log(
        tmp_path / f"{NAME}.xlsx",
        macros=[("2026-09-30", 2600, 80, 300, 175), ("2026-10-01", 2400, 80, 280, 150)],
    )
    _import(settings, new)
    _, result = _import(settings, old)  # imported later, but exported earlier
    daily = _by_date(result.macrofactor.daily_nutrition)
    assert daily.loc["2026-09-30", "calories_kcal"] == 2600
    assert (daily["export_ts"] == pd.Timestamp(EXPORT)).all()
    assert len(list((settings.raw_dir / SOURCE / FOOD_LOG).rglob("*.xlsx"))) == 2


# --- Strength (mf_workouts / mf_sets) ------------------------------------------------------


def test_sets_keep_order_types_sides_and_repeats(tmp_path):
    rows = [
        set_row(set_type="Warm-Up Set", **{"Weight (kg)": "60.0", "RIR": ""}),
        set_row(),
        set_row(),  # an identical repeated set: kept
        set_row(exercise="Lunge", set_type="Standard Set (L)", **{"Weight (kg)": "0.0"}),
        set_row(exercise="Lunge", set_type="Failure Set (R)", **{"Weight (kg)": "0.0"}),
        set_row(exercise="Curl", set_type="Myo Set", **{"Exercise Base Weight (kg)": "10.0"}),
        set_row(exercise="Curl", set_type="Mini-set"),
        set_row(
            exercise="Running",
            **{"Weight (kg)": "", "Reps": "", "RIR": "", "Duration": "600"},
            **{"Distance long (km)": "2.5"},
        ),
        set_row(
            exercise="Row",
            **{"Weight (kg)": "", "Reps": "", "RIR": "", "Duration": "120"},
            **{"Distance short (m)": "500.0"},
        ),
        set_row(day="2026-10-03", **{"Workout": "Push", "Workout Duration": 300}),
    ]
    path = workout_log(tmp_path / "w.csv", rows)
    workouts, sets, issues = build_workouts(path.read_bytes(), EXPORT)
    assert issues == []
    assert len(sets) == len(rows)
    legs = sets[sets["date"] == pd.Timestamp("2026-10-01")]
    assert legs["set_index"].tolist() == list(range(9))
    assert legs["set_type"].tolist() == [
        "warm_up",
        "standard",
        "standard",
        "standard",
        "failure",
        "myo",
        "mini",
        "standard",
        "standard",
    ]
    assert legs["side"].tolist()[3:5] == ["L", "R"] and legs["side"].iloc[:3].isna().all()
    assert legs["weight_kg"].iloc[3] == 0 and pd.isna(legs["weight_kg"].iloc[7])
    assert pd.isna(legs["rir"].iloc[0]) and legs["rir"].iloc[1] == 2
    assert legs["distance_m"].tolist()[7:] == [2500.0, 500.0]
    assert legs["base_weight_kg"].iloc[5] == 10

    workouts = _by_date(workouts)
    legs_workout = workouts.loc["2026-10-01"]
    assert legs_workout["workout_name"] == "Legs" and legs_workout["duration_s"] == 2700
    assert legs_workout["sets"] == 9 and legs_workout["exercises"] == 5
    assert legs_workout["sets_standard"] == 5 and legs_workout["sets_warm_up"] == 1
    assert legs_workout["sets_failure"] == legs_workout["sets_myo"] == 1
    assert workouts["workout_index"].tolist() == [0, 0]


def test_two_workouts_on_one_date_are_kept_apart(tmp_path):
    rows = [set_row(), set_row(**{"Workout": "Arms", "Workout Duration": 900}), set_row()]
    workouts, sets, _ = build_workouts(workout_log(tmp_path / "w.csv", rows).read_bytes(), EXPORT)
    assert workouts["workout_index"].tolist() == [0, 1, 2]  # contiguous runs, in file order
    assert sets["set_index"].tolist() == [0, 0, 0]


def test_unknown_set_type_and_bad_number_are_reported(tmp_path):
    rows = [set_row(set_type="Drop Set"), set_row(**{"Reps": "five"})]
    _, sets, issues = build_workouts(workout_log(tmp_path / "w.csv", rows).read_bytes(), EXPORT)
    assert {(i["check"], i["key"]) for i in issues} == {
        ("unreadable_number", "line 3"),
        ("unknown_set_type", "line 2"),
    }
    assert pd.isna(sets["set_type"].iloc[0]) and pd.isna(sets["reps"].iloc[1])


# --- Body weight (D13) and Garmin weight -----------------------------------------------------


def _garmin_weight(day: str, hour: int, kg: float) -> dict:
    """DateWeightDTO as the real API sends it: `weight` in grams, although the spec says
    kilograms (verified 2026-10-31)."""
    return {
        "calendarDate": day,
        "timestampGMT": f"{day}T{hour:02d}:00:00.000Z",
        "weight": round(kg * 1000),
        "bodyFat": None,
    }


def test_weight_endpoint_and_fields_are_in_pinned_spec():
    spec = json.loads((REPO_ROOT / "docs/garmin/personal-api-openapi.json").read_text("utf-8"))
    operation = spec["paths"][WEIGHT.path]["get"]
    items = operation["responses"]["200"]["content"]["application/json"]["schema"]["items"]
    fields = spec["components"]["schemas"][items["$ref"].split("/")[-1]]["properties"]
    assert {"calendarDate", "timestampGMT", "weight", "bodyFat"} <= set(fields)
    # If the spec ever changes its unit, recheck the grams conversion in parse_weight.
    assert "kilograms" in fields["weight"]["description"]


def test_macrofactor_first_then_garmin_earliest_of_day(settings, tmp_path, make_fetcher):
    fake = FakeGarmin()
    fake.weights = {
        date(2026, 10, 1): [_garmin_weight("2026-10-01", 6, 80.4)],
        date(2026, 10, 2): [
            _garmin_weight("2026-10-02", 18, 81.5),
            _garmin_weight("2026-10-02", 6, 80.6),
        ],
    }
    make_fetcher(fake).fetch_range(date(2026, 10, 1), date(2026, 10, 2))
    xlsx = food_log(tmp_path / f"{NAME}.xlsx", weights=[("2026-10-01", 80.2, 18.5)])
    _, result = _import(settings, xlsx)

    assert len(result.body_weight) == 4
    assert result.body_weight["source"].tolist() == ["macrofactor", "garmin", "garmin", "garmin"]
    daily = _by_date(result.daily_body_weight)
    assert daily.loc["2026-10-01", "weight_kg"] == 80.2
    assert daily.loc["2026-10-01", "source"] == "macrofactor"
    assert daily.loc["2026-10-01", "body_fat_pct"] == 18.5
    assert daily.loc["2026-10-02", "weight_kg"] == 80.6
    assert daily.loc["2026-10-02", "source"] == "garmin"


def test_garmin_weigh_in_deleted_upstream_disappears_on_refetch(settings, make_fetcher):
    fake = FakeGarmin()
    fake.weights = {date(2026, 10, 1): [_garmin_weight("2026-10-01", 6, 80.4)]}
    make_fetcher(fake).fetch_range(date(2026, 10, 1), date(2026, 10, 1))
    fake.weights = {}
    make_fetcher(fake).fetch_range(date(2026, 10, 1), date(2026, 10, 1))
    with Catalog(settings.catalog_path) as catalog:
        assert rebuild(settings, catalog).body_weight.empty


# --- Validation ----------------------------------------------------------------------------


def test_nutrition_checks(tmp_path):
    path = food_log(
        tmp_path / "a.xlsx",
        macros=[
            ("2026-10-01", 300, 5, 40, 20),  # implausibly low for a complete day
            ("2026-10-02", 1000, 50, 200, 150),  # macros imply 1850 kcal
            ("2026-10-31", 2500, 80, 300, 150),  # after the export
        ],
    )
    daily, _, _ = build_nutrition(path.read_bytes(), EXPORT)
    found = {(i["check"], i["key"]) for i in validate_nutrition(daily)}
    assert found == {
        ("implausible", "2026-10-01"),
        ("macros_exceed_kcal", "2026-10-02"),
        ("after_export", "2026-10-31"),
    }


# --- Alcohol and the export comparison (M10, D66, D70) -------------------------------------


def test_alcohol_is_imported_a_blank_logged_day_is_0_and_a_missing_day_null(tmp_path):
    daily = _nutrition(
        path=tmp_path / "a.xlsx",
        macros=[
            ("2026-10-01", 2500, 80, 300, 150),  # no Micronutrients row: blank
            ("2026-10-02", 2600, 80, 300, 150),
            # 2026-10-03 absent: missing
            ("2026-10-04", 2400, 80, 280, 150),  # a row with a blank cell
            ("2026-10-05", 0, 0, 0, 0),  # fasting
        ],
        alcohol=[("2026-10-02", 24.0), ("2026-10-04", None)],
        fasting=[("05/10/2026", "Yes")],
    )
    alcohol = daily["alcohol_g"]
    assert alcohol["2026-10-01"] == 0 and alcohol["2026-10-02"] == 24
    assert pd.isna(alcohol["2026-10-03"]) and daily.loc["2026-10-03", "log_status"] == "missing"
    assert alcohol["2026-10-04"] == 0 and alcohol["2026-10-05"] == 0
    # Unchanged by M10: 2600 − (4·150 + 4·300 + 9·80 + 7·24) = −88.
    assert daily.loc["2026-10-02", "kcal_unexplained"] == -88


def test_alcohol_in_other_units_is_reported_not_converted(settings, tmp_path):
    xlsx = food_log(
        tmp_path / f"{NAME}.xlsx",
        macros=[("2026-10-01", 2500, 80, 300, 150)],
        alcohol=[("2026-10-01", 1.0)],
        alcohol_header="Alcohol (oz)",
    )
    stats, result = _import(settings, xlsx)
    assert any("Micronutrients" in w and "Alcohol (g)" in w for w in stats.warnings)
    assert result.macrofactor.daily_nutrition["alcohol_g"].isna().all()


def test_more_than_200_g_of_alcohol_on_a_day_is_flagged(tmp_path):
    path = food_log(
        tmp_path / "a.xlsx",
        macros=[("2026-10-01", 4000, 80, 300, 150), ("2026-10-02", 3000, 80, 300, 150)],
        alcohol=[("2026-10-01", 250.0), ("2026-10-02", 200.0)],
    )
    daily, _, _ = build_nutrition(path.read_bytes(), EXPORT)
    found = [i for i in validate_nutrition(daily) if i["column"] == "alcohol_g"]
    assert [(i["check"], i["key"]) for i in found] == [("implausible", "2026-10-01")]


def test_a_new_export_is_compared_with_the_one_before_it(settings, tmp_path):
    old = food_log(
        tmp_path / "MacroFactor-20261020080000.xlsx",
        macros=[
            ("2026-10-01", 2500, 80, 300, 150),
            ("2026-10-02", 2400, 80, 300, 150),
            # 2026-10-03 not logged yet
            ("2026-10-04", 2000, 80, 300, 150),
            ("2026-10-05", 2500, 80, 300, 150),
        ],
        partial=[("04/10/2026", "Yes")],
        expenditure=[(f"2026-10-0{d}", 3000.0) for d in range(1, 6)],
    )
    new = food_log(
        tmp_path / f"{NAME}.xlsx",
        macros=[
            ("2026-10-01", 2500, 80, 300, 150),  # unchanged
            ("2026-10-02", 2450, 80, 300, 150),  # intake and estimate revised
            ("2026-10-03", 2300, 80, 300, 150),  # logged 17 days before the old export
            ("2026-10-04", 2600, 80, 300, 150),  # partial then, complete now: 16 days
            ("2026-10-05", 2500, 80, 300, 150),  # estimate moved by 0.2 kcal only
            ("2026-10-15", 2500, 80, 300, 150),  # after the old export's last day: 5 days
            ("2026-10-18", 2500, 80, 300, 150),  # 2 days
            ("2026-10-19", 2500, 80, 300, 150),  # 1 day
            ("2026-10-25", 2500, 80, 300, 150),  # after the old export: not counted
        ],
        expenditure=[
            ("2026-10-01", 3000.0),
            ("2026-10-02", 3010.0),
            ("2026-10-03", 3000.0),
            ("2026-10-04", 3000.0),
            ("2026-10-05", 3000.2),
        ],
    )
    _import(settings, new)
    _, result = _import(settings, old)  # imported later, exported earlier
    (row,) = result.export_changes.to_dict("records")
    assert row["export_ts"] == pd.Timestamp(EXPORT)
    assert row["previous_export_ts"] == pd.Timestamp("2026-10-20 08:00")
    assert (row["days_compared"], row["kcal_changed"], row["status_changed"]) == (5, 3, 2)
    assert row["estimate_changed"] == 1
    assert (row["logged_later_1_2"], row["logged_later_3_7"], row["logged_later_8_plus"]) == (
        2,
        1,
        2,
    )
    text = summarize(settings)
    assert "nutrition_export_changes: Export of 30 Oct 2026 against the one of 20 Oct 2026" in text


def test_a_single_export_cannot_be_compared_yet(settings, tmp_path):
    _, result = _import(
        settings, food_log(tmp_path / f"{NAME}.xlsx", macros=[("2026-10-01", 2500, 80, 300, 150)])
    )
    (row,) = result.export_changes.to_dict("records")
    assert row["export_ts"] == pd.Timestamp(EXPORT) and pd.isna(row["previous_export_ts"])
    assert pd.isna(row["days_compared"]) and pd.isna(row["logged_later_8_plus"])
    assert "the only one: changes to past days cannot be checked yet" in summarize(settings)


def test_weight_checks():
    scale = pd.DataFrame(
        {
            "date": pd.to_datetime(["2026-10-01", "2026-10-02", "2026-10-10"]),
            "weight_kg": [80.0, 84.0, 250.0],
            "body_fat_pct": None,
            "export_ts": pd.Timestamp(EXPORT),
        }
    )
    garmin = pd.DataFrame(
        {
            "date": pd.to_datetime(["2026-10-01"]),
            "measured_utc": pd.to_datetime(["2026-10-01T06:00Z"]),
            "weight_kg": [81.5],
            "body_fat_pct": None,
            "source": "garmin",
        }
    )
    body_weight = build_body_weight(scale, garmin)
    found = {(i["check"], i["key"]) for i in validate_body_weight(body_weight)}
    assert found == {
        ("weight_jump", "2026-10-02/macrofactor"),
        ("implausible", "2026-10-10/macrofactor"),
        ("sources_disagree", "2026-10-01"),
    }
    assert len(build_daily_body_weight(body_weight)) == 3


def test_short_workout_is_reported(settings, tmp_path):
    rows = [set_row(**{"Workout Duration": 300}), set_row(day="2026-10-02")]
    _, result = _import(settings, workout_log(tmp_path / f"{NAME}.csv", rows))
    report = result.report
    short = report[report["check"] == "short_workout"]
    assert short["key"].tolist() == ["2026-10-01"]


# --- Pipeline ------------------------------------------------------------------------------


def test_rebuild_reproduces_identical_macrofactor_parquet(settings, tmp_path):
    xlsx = food_log(
        tmp_path / f"{NAME}.xlsx",
        macros=[("2026-10-01", 2500, 80, 300, 150), ("2026-10-03", 0, 0, 0, 0)],
        weights=[("2026-10-01", 80.2, None)],
        fasting=[("03/10/2026", "Yes")],
    )
    csv = workout_log(tmp_path / f"{NAME}.csv", [set_row(), set_row(set_type="Warm-Up Set")])
    _import(settings, xlsx, csv)
    first = {p.name: p.read_bytes() for p in settings.processed_dir.glob("*.parquet")}
    shutil.rmtree(settings.processed_dir)
    with Catalog(settings.catalog_path) as catalog:
        rebuild(settings, catalog)
    second = {p.name: p.read_bytes() for p in settings.processed_dir.glob("*.parquet")}
    assert first == second and "daily_nutrition.parquet" in first


def test_everything_works_without_macrofactor(settings):
    with Catalog(settings.catalog_path) as catalog:
        result = rebuild(settings, catalog)
    assert result.macrofactor.daily_nutrition.empty and result.body_weight.empty
    assert list(result.macrofactor.daily_nutrition.columns)[:2] == ["date", "calories_kcal"]


def test_summary_shows_coverage_per_year(settings, tmp_path, monkeypatch):
    xlsx = food_log(
        tmp_path / f"{NAME}.xlsx",
        macros=[("2025-12-31", 2500, 80, 300, 150), ("2026-01-02", 2500, 80, 300, 150)],
        weights=[("2026-01-02", 80.0, None)],
    )
    csv = workout_log(tmp_path / f"{NAME}.csv", [set_row()])
    _import(settings, xlsx, csv)
    text = summarize(settings)
    assert "daily_nutrition: 3 days" in text
    assert "2025        1       0       0       0   100% of 1" in text
    assert "2026        1       0       0       1   100% of 1" in text
    assert "2026      1 /     0" in text
    assert "mf_workouts: 1 workouts, 1 sets" in text


@pytest.mark.parametrize("folder", [True, False])
def test_cli_import_macrofactor(settings, tmp_path, monkeypatch, capsys, folder):
    monkeypatch.setattr("coach.cli.load_settings", lambda: settings)
    settings.inbox_dir.mkdir(parents=True)
    food_log(settings.inbox_dir / f"{NAME}.xlsx", macros=[("2026-10-01", 2500, 80, 300, 150)])
    args = ["import-macrofactor"] + ([] if folder else [str(settings.inbox_dir / f"{NAME}.xlsx")])
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "Imported 1 file(s)" in out and "1 nutrition days" in out
