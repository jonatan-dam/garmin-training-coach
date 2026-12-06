"""M11's inputs (docs/preregistration/m11.md, sections 3-4), on made-up tables only.

Hand-computed fixtures for every input, and the leak tests of acceptance 2: changing or removing
anything dated after an input's cut-off leaves that input unchanged, for every input and both
targets.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from coach.analysis import views
from coach.config import Settings
from coach.features.nutrition import build_nutrition_features
from coach.models import inputs
from coach.models.inputs import (
    ALL_INPUTS,
    BASE_INPUTS,
    FOOD_INPUTS,
    HRV_SCORE,
    MODEL_TABLE_FILES,
    RATING,
    input_frame,
    target_rows,
)
from coach.transform.macrofactor import NUTRITION_COLUMNS
from tests import model_data as md
from tests.dashboard_data import write_processed

P = md.day("2026-03-11")  # a Wednesday


def _week_tables() -> views.Tables:
    """Ten days to 2026-03-12 with a different, known value on each date."""
    dates = pd.date_range("2026-03-03", "2026-03-12", freq="D")
    i = np.arange(len(dates), dtype="float64")
    return md.tables(
        recovery_baseline=md.baseline(
            dates,
            hrv_last_night_avg=10 + i,  # 2026-03-11 is index 8
            hrv_last_night_avg_trend=20 + i,
            sleep_s=30 + i,
            rhr_bpm=40 + i,
            stress_avg=50 + i,
        ),
        daily_load=md.load(dates, 100 + i, sessions=[1, 0, 0, 1, 0, 0, 1, 0, 1, 0]),
        journal_morning=md.journal(dates, [3, 4, 5, 6, 7, 8, 2, 9, 1, 5]),
        daily_flags=md.flags(dates, ["none"] * 7 + ["above_neck", "none", None]),
        nutrition_features=md.nutrition_features(
            dates, kcal_28d=3000 + i, kcal_7d_vs_28d=-50 + i, protein_28d=150 + i
        ),
        weight_features=md.weight_features(dates, 80 + i / 10, change=-1 + i / 10),
        daily_nutrition=md.daily_nutrition(dates),
    )


def _one(target, tables, day=P) -> pd.Series:
    return input_frame(target, tables, [day]).iloc[0]


def test_t1_reads_the_night_of_p_and_everything_else_from_before():
    row = _one(RATING, _week_tables())
    # 2026-03-11 is index 8; P-1 index 7; P-2 index 6; P-7 .. P-1 is indexes 1 .. 7.
    assert row["hrv_score"] == 18 and row["hrv_trend_score"] == 28 and row["sleep_score"] == 38
    assert row["rhr_score"] == 47 and row["stress_score"] == 57
    assert row["trimp_1d"] == 107
    assert row["trimp_7d"] == sum(100 + i for i in range(1, 8))
    assert row["trimp_28d"] == sum(100 + i for i in range(0, 8))
    assert row["strength_sessions_7d"] == 2  # indexes 3 and 6
    assert row["weekend"] == 0
    assert row["weight_7d"] == pytest.approx(80.7) and row["weight_change_28d"] == pytest.approx(
        -0.3
    )
    assert row["rating_prev"] == 9 and row["illness_prev"] == 1
    assert row["kcal_28d"] == 3006 and row["kcal_7d_vs_28d"] == -44 and row["protein_28d"] == 156
    assert row["days_logged_7"] == 7
    assert row["food_covered"] and row["food_full"]


def test_t2_reads_the_night_before_and_the_day_before():
    row = _one(HRV_SCORE, _week_tables())
    assert row["hrv_score"] == 17 and row["hrv_trend_score"] == 27 and row["sleep_score"] == 37
    assert row["rhr_score"] == 47 and row["stress_score"] == 57 and row["trimp_1d"] == 107
    assert row["weight_7d"] == pytest.approx(80.7) and row["kcal_28d"] == 3006


def test_weekend_is_the_target_date_itself():
    tables = _week_tables()
    saturday, sunday, monday = md.day("2026-03-07"), md.day("2026-03-08"), md.day("2026-03-09")
    frame = input_frame(RATING, tables, [saturday, sunday, monday])
    assert list(frame["weekend"]) == [1.0, 1.0, 0.0]


def test_illness_codes_none_as_0_any_other_answer_as_1_and_unknown_as_missing():
    tables = _week_tables()
    days = [md.day("2026-03-10"), md.day("2026-03-11"), md.day("2026-03-12"), md.day("2026-03-13")]
    illness = input_frame(RATING, tables, days)["illness_prev"].tolist()
    assert illness[:2] == [0.0, 1.0]  # P-1 = 9 Mar ("none"), 10 Mar ("above_neck")
    assert illness[2] == 0.0  # 11 Mar: none
    assert np.isnan(illness[3])  # 12 Mar: no answer


def test_strength_sessions_need_6_of_7_days_observed():
    dates = pd.date_range("2026-03-03", "2026-03-12", freq="D")
    covered = [1, 2, 3, 4, 5, 6, 5, 6, 7, 7]
    sessions = pd.array([1, 0, 0, 1, None, 0, 1, None, 1, 0], dtype="Int64")
    tables = md.tables(daily_load=md.load(dates, np.ones(10), sessions=sessions, covered=covered))
    frame = input_frame(RATING, tables, [md.day("2026-03-10"), md.day("2026-03-11")])
    assert np.isnan(frame["strength_sessions_7d"].iloc[0])  # P-1 = 9 Mar: 5 of 7 covered
    assert frame["strength_sessions_7d"].iloc[1] == 2  # 4 .. 10 Mar, nulls skipped: 1 + 1


def test_missing_rows_are_missing_never_zero():
    frame = input_frame(RATING, md.tables(), [P])
    for name in ALL_INPUTS:
        if name == "weekend":
            continue
        assert np.isnan(frame[name].iloc[0]), name
    assert not frame["food_covered"].iloc[0] and not frame["food_full"].iloc[0]


def test_an_empty_food_row_the_export_covers_reads_nothing_logged():
    """Acceptance 6: a covered date in a stretch without logging has `days_logged_7` = 0 and
    null trends (M10's minimums), so it is in comparison 3 but not in comparison 4."""
    dates = pd.date_range("2026-01-01", periods=51, freq="D")
    status = ["complete"] * 30 + ["missing"] * 20 + ["complete"]
    daily = pd.DataFrame(
        {
            "date": dates,
            "calories_kcal": [3000.0 if s == "complete" else np.nan for s in status],
            "protein_g": [160.0 if s == "complete" else np.nan for s in status],
            "log_status": status,
            "macros_logged": [s == "complete" for s in status],
            "macros_complete": [s == "complete" for s in status],
            "export_ts": dates.max() + pd.Timedelta(days=2),
        }
    )
    daily = daily.reindex(columns=list(NUTRITION_COLUMNS)).astype(NUTRITION_COLUMNS)
    features = build_nutrition_features(daily)
    tables = md.tables(nutrition_features=features, daily_nutrition=daily)
    gap_day = dates[44]  # 14 Feb, the 15th day without a log
    row = _one(RATING, tables, gap_day + pd.Timedelta(days=2))
    assert row["days_logged_7"] == 0
    assert np.isnan(row["kcal_28d"]) and np.isnan(row["kcal_7d_vs_28d"])
    assert np.isnan(row["protein_28d"])
    assert row["food_covered"] and not row["food_full"]
    after = _one(RATING, tables, dates[-1] + pd.Timedelta(days=3))  # P-2 after the last day
    assert not after["food_covered"] and np.isnan(after["days_logged_7"])


def test_target_rows_are_check_ins_with_a_rating_and_scored_nights():
    tables = _week_tables()
    journal = tables.frames["journal_morning"]
    journal.loc[2, "recovery"] = pd.NA
    rows = target_rows(RATING, tables)
    assert len(rows) == 9 and rows["target"].tolist()[:3] == [3, 4, 6]
    assert list(rows.columns) == list(inputs.ROW_COLUMNS)
    nights = target_rows(HRV_SCORE, tables)
    assert len(nights) == 10 and nights["target"].iloc[-1] == 19


def test_food_and_weight_come_only_from_m10s_helpers_called_with_p(monkeypatch):
    """Acceptance 2: food only through `nutrition_row_for_morning` (P-2), weight only through
    `weight_row_for_morning` (P-1), each called with P."""
    calls = {"food": [], "weight": []}
    food, weight = inputs.nutrition_row_for_morning, inputs.weight_row_for_morning

    def spy_food(table, morning):
        calls["food"].append(pd.Timestamp(morning))
        return food(table, morning)

    def spy_weight(table, morning):
        calls["weight"].append(pd.Timestamp(morning))
        return weight(table, morning)

    monkeypatch.setattr(inputs, "nutrition_row_for_morning", spy_food)
    monkeypatch.setattr(inputs, "weight_row_for_morning", spy_weight)
    tables = _week_tables()
    rows = target_rows(RATING, tables)
    assert calls["food"] == list(rows["date"]) == calls["weight"]
    features = tables.frames["nutrition_features"]
    for p, kcal in zip(rows["date"], rows["kcal_28d"], strict=True):
        expected = food(features, p)["kcal_28d"].iloc[0]
        assert (np.isnan(kcal) and pd.isna(expected)) or kcal == expected


# --- leak tests on the made-up athlete (acceptance 2) -------------------------------------------


@pytest.fixture(scope="module")
def athlete_tables(tmp_path_factory) -> views.Tables:
    folder: Path = tmp_path_factory.mktemp("m11-athlete")
    settings = Settings(data_dir=folder / "data", db_dir=folder / "local")
    write_processed(settings, pd.Timestamp("2026-11-04"), referee=False, food_ends_days_ago=2)
    return views.load_tables(settings.processed_dir, files=MODEL_TABLE_FILES)


DATE_COLUMNS = {"journal_morning": "entry_date"}


def _date_column(name: str) -> str:
    return DATE_COLUMNS.get(name, "date")


def _scrambled(tables: views.Tables, after: pd.Timestamp, seed: int) -> views.Tables:
    """Every value of every table on dates after `after` replaced: numbers by random numbers,
    answers by other answers, missing by present and present by missing."""
    rng = np.random.default_rng(seed)
    frames = {}
    for name, frame in tables.frames.items():
        frame = frame.copy()
        dates = pd.to_datetime(frame[_date_column(name)]).dt.normalize()
        late = (dates > after).to_numpy()
        n = int(late.sum())
        for column in frame.columns:
            if column in (_date_column(name), "metric") or n == 0:
                continue
            series = frame[column]
            if pd.api.types.is_bool_dtype(series.dtype):
                values = pd.array(rng.random(n) < 0.5, dtype=series.dtype)
            elif pd.api.types.is_integer_dtype(series.dtype):
                values = pd.array(rng.integers(0, 11, n), dtype=series.dtype)
            elif pd.api.types.is_float_dtype(series.dtype):
                values = rng.normal(0, 50, n)
                values[rng.random(n) < 0.2] = np.nan
            elif pd.api.types.is_datetime64_any_dtype(series.dtype):
                continue
            else:
                choices = ["none", "above_neck", "yes", "no", None]
                values = pd.array(rng.choice(np.array(choices, dtype=object), n), dtype="string")
                if series.dtype != "string":
                    values = values.astype(object)
            frame.loc[late, column] = values
        frames[name] = frame
    return views.Tables(frames=frames)


def _truncated(tables: views.Tables, after: pd.Timestamp) -> views.Tables:
    frames = {}
    for name, frame in tables.frames.items():
        dates = pd.to_datetime(frame[_date_column(name)]).dt.normalize()
        frames[name] = frame[(dates <= after).to_numpy()].reset_index(drop=True)
    return views.Tables(frames=frames)


def _check_cut_off(target, tables, mornings):
    names = (*target.food_model_inputs, "food_covered", "food_full")
    by_cut = {}
    for name in names:
        cut = target.cut_off(name) if name in ALL_INPUTS else inputs.FOOD_DAYS_BACK
        by_cut.setdefault(cut, []).append(name)
    checked = 0
    for p in mornings:
        before = input_frame(target, tables, [p]).iloc[0]
        for cut, group in by_cut.items():
            limit = p - pd.Timedelta(days=cut)
            for seed, changed in enumerate(
                (
                    _scrambled(tables, limit, 1),
                    _scrambled(tables, limit, 2),
                    _truncated(tables, limit),
                )
            ):
                after = input_frame(target, changed, [p]).iloc[0]
                for name in group:
                    a, b = before[name], after[name]
                    same = (pd.isna(a) and pd.isna(b)) or a == b
                    assert same, f"{target.code} {name} on {p.date()} (variant {seed}): {a} -> {b}"
                    checked += 1
    return checked


@pytest.mark.parametrize("target", [RATING, HRV_SCORE], ids=["T1", "T2"])
def test_no_input_changes_when_anything_after_its_cut_off_changes(athlete_tables, target):
    rows = target_rows(target, athlete_tables)
    assert len(rows) >= 20
    picks = rows["date"].iloc[[3, len(rows) // 2, len(rows) - 2]].tolist()
    checked = _check_cut_off(target, athlete_tables, picks)
    assert checked == 3 * 3 * len((*target.food_model_inputs, "food_covered", "food_full"))


def test_the_inputs_have_values_on_the_athlete(athlete_tables):
    """The leak test means little if the inputs were all missing: most have values."""
    rows = target_rows(RATING, athlete_tables)
    present = rows[list(RATING.food_model_inputs)].notna().mean()
    assert (present > 0.5).all(), present[present <= 0.5]


def test_t1_never_reads_the_check_in_of_p_except_as_its_target(athlete_tables):
    rows = target_rows(RATING, athlete_tables)
    p = rows["date"].iloc[-3]
    frames = {name: frame.copy() for name, frame in athlete_tables.frames.items()}
    journal = frames["journal_morning"]
    on_p = (pd.to_datetime(journal["entry_date"]).dt.normalize() == p).to_numpy()
    journal.loc[on_p, ["illness", "saw_garmin_first"]] = ["below_neck_or_fever", "yes"]
    journal.loc[on_p, "recovery"] = 0 if rows["target"].iloc[-3] != 0 else 10
    flag_rows = (pd.to_datetime(frames["daily_flags"]["date"]) == p).to_numpy()
    frames["daily_flags"].loc[flag_rows, "illness"] = "below_neck_or_fever"
    changed = target_rows(RATING, views.Tables(frames=frames))
    before, after = rows.set_index("date").loc[p], changed.set_index("date").loc[p]
    assert before["target"] != after["target"]
    pd.testing.assert_series_equal(
        before[list(RATING.food_model_inputs)], after[list(RATING.food_model_inputs)]
    )


def test_t2_never_reads_the_night_of_p(athlete_tables):
    rows = target_rows(HRV_SCORE, athlete_tables)
    for p in rows["date"].iloc[[10, -5]]:
        before = input_frame(HRV_SCORE, athlete_tables, [p]).iloc[0]
        scrambled = _scrambled(athlete_tables, p - pd.Timedelta(days=1), 7)
        after = input_frame(HRV_SCORE, scrambled, [p]).iloc[0]
        for name in BASE_INPUTS + FOOD_INPUTS:
            assert (pd.isna(before[name]) and pd.isna(after[name])) or before[name] == after[name]
