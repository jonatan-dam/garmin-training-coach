"""M10: nutrition and weight features, version 1 (docs/preregistration/m10.md, sections 1-5).

Tiny synthetic tables with hand-computed values. Nothing here is real data.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from coach.analysis import views
from coach.config import REPO_ROOT, Settings
from coach.features.nutrition import (
    M11_NUTRITION_SET,
    NUTRITION_FEATURE_COLUMNS,
    NUTRITION_FEATURES_VERSION,
    build_nutrition_features,
    nutrition_row_for_morning,
)
from coach.features.weight import (
    WEIGHT_FEATURE_COLUMNS,
    build_weight_features,
    weight_row_for_morning,
)
from coach.transform.macrofactor import NUTRITION_COLUMNS
from tests.dashboard_data import typed, write_processed

START = pd.Timestamp("2026-03-02")  # a Monday
EXPORT = pd.Timestamp("2026-06-01 20:00")
NOTE = REPO_ROOT / "docs" / "preregistration" / "m10.md"
C = {}  # a complete day of 2,000 kcal
M = {"log_status": "missing"}


def nutrition(*days: dict) -> pd.DataFrame:
    """One day per argument from START; each dict overrides a complete day."""
    rows = []
    for i, day in enumerate(days):
        logged = day.get("log_status", "complete") != "missing"
        value = (lambda v: v) if logged else (lambda v: None)
        rows.append(
            {
                "date": START + pd.Timedelta(days=i),
                "calories_kcal": value(2000.0),
                "protein_g": value(100.0),
                "carbs_g": value(200.0),
                "fat_g": value(50.0),
                "alcohol_g": value(0.0),
                "log_status": "complete",
                "macros_logged": value(True),
                "macros_complete": value(True),
                "expenditure_kcal": 2500.0,
                "export_ts": EXPORT,
            }
            | day
        )
    return typed(rows, NUTRITION_COLUMNS)


def on(features: pd.DataFrame, day_number: int) -> pd.Series:
    """The row of the n-th day (1 = START)."""
    return features.set_index("date").loc[START + pd.Timedelta(days=day_number - 1)]


# --- the rules (section 3) -------------------------------------------------------------------


def test_missing_and_partial_days_are_left_out_and_a_fasting_day_is_a_real_zero():
    fasting = {
        "log_status": "fasting",
        "calories_kcal": 0.0,
        "protein_g": 0.0,
        "carbs_g": 0.0,
        "fat_g": 0.0,
    }
    table = nutrition(C, C, fasting, {"log_status": "partial", "calories_kcal": 9000.0}, M, C, C)
    row = on(build_nutrition_features(table), 7)
    assert row["days_logged_7"] == 5
    assert row["kcal_7d"] == (4 * 2000 + 0) / 5 == 1600


def test_windows_need_5_of_7_and_20_of_28():
    four = build_nutrition_features(nutrition(C, C, M, M, C, M, C))
    five = build_nutrition_features(nutrition(C, C, M, C, C, M, C))
    assert pd.isna(on(four, 7)["kcal_7d"]) and on(five, 7)["kcal_7d"] == 2000
    nineteen = build_nutrition_features(nutrition(*[C] * 19, *[M] * 9))
    twenty = build_nutrition_features(nutrition(*[C] * 20, *[M] * 8))
    assert nineteen["kcal_28d"].isna().all()
    assert on(twenty, 28)["kcal_28d"] == 2000 and on(twenty, 28)["days_logged_28"] == 20
    assert pd.isna(on(twenty, 19)["kcal_28d"]) and on(twenty, 20)["kcal_28d"] == 2000


def test_the_difference_is_null_when_either_side_is():
    features = build_nutrition_features(nutrition(*[C] * 6, {"calories_kcal": 3400.0}, *[C] * 13))
    assert pd.isna(on(features, 19)["kcal_7d_vs_28d"]), "no 28-day mean yet"
    # Day 20: the 7-day mean (days 14..20) is 2000; the 28-day mean (days 1..20) is 2070.
    assert on(features, 20)["kcal_7d"] == 2000
    assert on(features, 20)["kcal_28d"] == pytest.approx((19 * 2000 + 3400) / 20)
    assert on(features, 20)["kcal_7d_vs_28d"] == pytest.approx(2000 - 2070)


def test_macros_count_only_on_days_with_macros_logged_and_stay_lower_bounds():
    calories_only = {
        "protein_g": None,
        "carbs_g": None,
        "fat_g": None,
        "macros_logged": False,
        "macros_complete": False,
    }
    half = [C if i % 2 == 0 else {"macros_complete": False} for i in range(20)]
    table = nutrition(*half, *[calories_only] * 5)
    row = on(build_nutrition_features(table), 25)
    assert row["protein_28d"] == 100 and row["carbs_28d"] == 200 and row["fat_28d"] == 50
    assert row["macros_complete_share_28d"] == 0.5, "of the 20 macro days, not of all 25"
    assert row["kcal_28d"] == 2000 and row["days_logged_28"] == 25
    fewer = on(build_nutrition_features(nutrition(*half[:19], *[calories_only] * 6)), 25)
    assert pd.isna(fewer["protein_28d"]) and pd.isna(fewer["macros_complete_share_28d"])


def test_the_complete_share_counts_only_macro_days_with_a_known_share():
    unknown = {"macros_complete": None}
    table = nutrition(*[C] * 19, unknown, *[{"macros_complete": False}])
    row = on(build_nutrition_features(table), 21)
    assert row["protein_28d"] == 100, "21 macro days"
    assert row["macros_complete_share_28d"] == pytest.approx(19 / 20)


def test_alcohol_day_is_false_on_a_blank_usable_day_and_null_off_usable_days():
    table = nutrition(
        C,  # alcohol 0: none logged
        {"alcohol_g": 24.0},
        M,
        {"log_status": "partial", "alcohol_g": 30.0},
        {"alcohol_g": None},  # a usable day without a value: unknown
    )
    days = build_nutrition_features(table)["alcohol_day"]
    assert pd.notna(days.iloc[0]) and not days.iloc[0]
    assert bool(days.iloc[1]) is True
    assert days.iloc[2:].isna().all()
    old = build_nutrition_features(table.drop(columns="alcohol_g"))
    assert old["alcohol_day"].isna().all(), "a table built before M10"


def test_one_row_per_date_of_daily_nutrition_with_its_export():
    table = nutrition(C, M, C)
    features = build_nutrition_features(table)
    assert list(features["date"]) == list(table["date"])
    assert (features["export_ts"] == EXPORT).all()
    assert dict(features.dtypes.astype(str)) == NUTRITION_FEATURE_COLUMNS
    assert build_nutrition_features(nutrition()).empty


# --- no look-ahead (acceptance 2) ------------------------------------------------------------


@pytest.mark.parametrize("cut", [10, 25, 40])
def test_changing_anything_after_a_date_leaves_its_row_unchanged(cut):
    rng = np.random.default_rng(cut)
    days = [
        {"calories_kcal": float(v), "alcohol_g": float(a)}
        for v, a in zip(rng.integers(1500, 3500, 45), rng.integers(0, 2, 45) * 20, strict=True)
    ]
    full = build_nutrition_features(nutrition(*days))
    changed = [*days[:cut], *[{"calories_kcal": 9999.0, "alcohol_g": 99.0}] * (45 - cut)]
    after = build_nutrition_features(nutrition(*changed))
    pd.testing.assert_frame_equal(full.iloc[:cut], after.iloc[:cut])
    truncated = build_nutrition_features(nutrition(*days[:cut]))
    pd.testing.assert_frame_equal(full.iloc[:cut], truncated)


def test_a_prediction_on_the_morning_of_p_reads_the_row_for_p_minus_2():
    features = build_nutrition_features(
        nutrition(*[{"calories_kcal": 2000.0 + i} for i in range(10)])
    )
    morning = START + pd.Timedelta(days=9, hours=7)
    row = nutrition_row_for_morning(features, morning)
    assert len(row) == 1 and row["date"].iloc[0] == START + pd.Timedelta(days=7)
    assert row["kcal_7d"].iloc[0] == pytest.approx(np.mean([2000 + i for i in range(1, 8)]))
    assert dict(row.dtypes.astype(str)) == NUTRITION_FEATURE_COLUMNS
    gone = nutrition_row_for_morning(features, START + pd.Timedelta(days=30))
    assert gone["date"].iloc[0] == START + pd.Timedelta(days=28)
    assert gone.drop(columns="date").isna().all(axis=None), "missing row: all null, never 0"


def test_m11s_nutrition_set_is_the_notes():
    assert M11_NUTRITION_SET == ("kcal_28d", "kcal_7d_vs_28d", "protein_28d", "days_logged_7")
    assert set(M11_NUTRITION_SET) <= set(NUTRITION_FEATURE_COLUMNS)
    assert "alcohol_day" not in M11_NUTRITION_SET
    for table in (NUTRITION_FEATURE_COLUMNS, WEIGHT_FEATURE_COLUMNS):
        assert not any("expenditure" in column for column in table)


def test_the_version_is_the_notes():
    text = NOTE.read_text(encoding="utf-8")
    assert NUTRITION_FEATURES_VERSION == 1
    assert f"NUTRITION_FEATURES_VERSION = {NUTRITION_FEATURES_VERSION}" in text


# --- weight (section 4) ----------------------------------------------------------------------


def weights(*pairs) -> pd.DataFrame:
    """(day number from 1, kg) weigh-ins."""
    return pd.DataFrame(
        {
            "date": [START + pd.Timedelta(days=d - 1) for d, _ in pairs],
            "weight_kg": [kg for _, kg in pairs],
            "source": "macrofactor",
        }
    )


def test_the_7_day_weight_needs_3_weigh_ins():
    features = build_weight_features(weights((1, 80.0), (3, 81.0), (9, 82.0), (10, 83.0)))
    assert len(features) == 10, "one row per date from the first weigh-in to the last"
    assert features["weight_7d"].isna().all(), "never 3 weigh-ins within 7 days"
    assert list(features["weigh_ins_7"]) == [1, 1, 2, 2, 2, 2, 2, 1, 2, 2]
    features = build_weight_features(weights((1, 80.0), (3, 81.0), (5, 82.0)))
    assert features["weight_7d"].iloc[-1] == 81 and features["weight_7d"].iloc[:-1].isna().all()


def test_the_28_day_change_compares_two_7_day_means():
    pairs = [(d, 80.0) for d in range(1, 8)] + [(d, 79.0) for d in range(29, 36)]
    features = build_weight_features(weights(*pairs)).set_index("date")
    day = START + pd.Timedelta(days=34)  # day 35: its 7-day mean 79, day 7's mean 80
    assert features.loc[day, "weight_change_28d"] == pytest.approx(-1.0)
    assert pd.isna(features.loc[START + pd.Timedelta(days=29), "weight_change_28d"]), (
        "day 30: day 2 has no 7-day mean"
    )
    assert pd.isna(features.loc[START + pd.Timedelta(days=27), "weight_change_28d"]), (
        "day 28: no mean of its own yet"
    )


def test_weight_reads_one_day_back_and_works_from_garmin_alone():
    garmin = weights((1, 80.0), (2, 80.4), (3, 80.2)).assign(source="garmin")
    features = build_weight_features(garmin)
    row = weight_row_for_morning(features, START + pd.Timedelta(days=3, hours=6))
    assert row["date"].iloc[0] == START + pd.Timedelta(days=2)
    assert row["weight_7d"].iloc[0] == pytest.approx(80.2)
    assert dict(features.dtypes.astype(str)) == WEIGHT_FEATURE_COLUMNS
    assert build_weight_features(None).empty and build_weight_features(weights()).empty


def test_weight_features_never_look_ahead():
    pairs = [(d, 80.0 + d / 10) for d in range(1, 50)]
    full = build_weight_features(weights(*pairs))
    changed = build_weight_features(weights(*pairs[:30], *[(d, 99.0) for d in range(31, 50)]))
    pd.testing.assert_frame_equal(full.iloc[:30], changed.iloc[:30])


# --- same numbers as the Nutrition page (acceptance 6, D49) ----------------------------------


@pytest.fixture(scope="module")
def athlete(tmp_path_factory) -> views.Tables:
    folder = tmp_path_factory.mktemp("athlete")
    settings = Settings(data_dir=folder / "data", db_dir=folder / "local")
    write_processed(settings, pd.Timestamp("2026-11-04"), referee=False)
    return views.load_tables(settings.processed_dir)


def test_the_features_equal_the_nutrition_pages_lines_on_every_date(athlete):
    daily = athlete.get("daily_nutrition")
    features = build_nutrition_features(daily).set_index("date")
    calories = views.calorie_trends(daily).set_index("date")
    macros = views.macro_trends(daily).set_index("date")
    pairs = {
        "kcal_7d": calories["7-day average"],
        "kcal_28d": calories["28-day average"],
        "protein_28d": macros["Protein"],
        "carbs_28d": macros["Carbs"],
        "fat_28d": macros["Fat"],
        "macros_complete_share_28d": macros["complete_share"],
    }
    assert features[["kcal_7d", "protein_28d"]].notna().sum().min() > 200
    for column, page in pairs.items():
        np.testing.assert_allclose(
            features[column].to_numpy(), page.reindex(features.index).to_numpy(), equal_nan=True
        )


def test_the_7_day_weight_equals_the_dashboards_on_every_date(athlete):
    features = build_weight_features(athlete.get("daily_body_weight")).set_index("date")
    page = views.weight_trend(athlete).set_index("date")["average"]
    assert features["weight_7d"].notna().sum() > 200
    np.testing.assert_allclose(
        features["weight_7d"].to_numpy(), page.reindex(features.index).to_numpy(), equal_nan=True
    )
