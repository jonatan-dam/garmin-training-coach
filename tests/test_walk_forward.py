"""M11's references, model and walk-forward (docs/preregistration/m11.md, sections 5-7), on
made-up tables only. Acceptance 2's last point: each test week's fits see only rows dated before
its Monday, with fill values and scaling from those rows only."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from coach.analysis.views import Tables
from coach.evaluate import walk_forward as wf
from coach.models import ridge
from coach.models.inputs import HRV_SCORE, RATING, T2_FORWARD_FROM, T2_HISTORY_LAST
from coach.models.references import references
from tests import model_data as md

# --- references (section 6) -----------------------------------------------------------------------


def _ratings(pairs) -> pd.Series:
    return pd.Series(
        [float(v) for _, v in pairs], index=pd.DatetimeIndex([md.day(d) for d, _ in pairs])
    )


def test_usual_is_the_28_day_median_with_14_check_ins_else_all_earlier():
    p = md.day("2026-03-01")
    days = pd.date_range(end=p - pd.Timedelta(days=1), periods=28, freq="D")
    recent = [(d.date().isoformat(), 6 if i % 2 else 8) for i, d in enumerate(days) if i % 2 == 0]
    older = [("2026-01-01", 1), ("2026-01-02", 1)]
    # 14 check-ins in P-28 .. P-1, all 8 (even positions): the usual is 8.
    found = references(RATING, _ratings(older + recent), [p])
    assert found["usual"].iloc[0] == 8.0
    # 13 check-ins: the median of all earlier, 13 eights and two ones -> 8.
    fewer = references(RATING, _ratings(older + recent[1:]), [p])
    assert fewer["usual"].iloc[0] == 8.0
    small = _ratings([("2026-02-20", 2), ("2026-02-21", 5), ("2026-02-22", 9), ("2026-02-23", 4)])
    assert references(RATING, small, [p])["usual"].iloc[0] == 4.5  # all four: median 4.5
    assert np.isnan(references(RATING, small, [md.day("2026-02-20")])["usual"].iloc[0])


def test_yesterday_is_p_minus_1_else_the_latest_week_else_usual():
    ratings = _ratings([("2026-03-01", 3), ("2026-03-04", 7), ("2026-03-05", 2)])
    found = references(RATING, ratings, [md.day("2026-03-06"), md.day("2026-03-07")])
    assert found["yesterday"].tolist() == [2.0, 2.0]  # P-1; then the latest of P-7 .. P-2
    late = references(RATING, ratings, [md.day("2026-03-13")])  # P-7 = 6 Mar: nothing
    assert late["yesterday"].iloc[0] == late["usual"].iloc[0] == 3.0


def test_t2_references_are_0_and_the_score_the_night_before():
    scores = _ratings([("2026-03-01", 1.5), ("2026-03-02", -0.5)])
    found = references(HRV_SCORE, scores, [md.day("2026-03-02"), md.day("2026-03-04")])
    assert found["usual"].tolist() == [0.0, 0.0]
    assert found["yesterday"].tolist() == [1.5, 0.0]


# --- the model (section 5) ------------------------------------------------------------------------


def test_the_pipeline_is_the_notes():
    pipeline = ridge.make_pipeline()
    fill, scale, model = (step for _, step in pipeline.steps)
    assert [name for name, _ in pipeline.steps] == ["fill", "scale", "ridge"]
    assert fill.strategy == "median" and fill.keep_empty_features is True
    assert scale.with_mean and scale.with_std
    assert model.alpha == 10.0 and model.solver == "cholesky" and model.fit_intercept


def _rows(x, y, **more) -> pd.DataFrame:
    n = len(y)
    return pd.DataFrame(
        {"date": pd.date_range("2026-01-01", periods=n), "target": y, "x": x, **more}
    )


@pytest.mark.parametrize("n, shrink", [(28, 28 / 38), (400, 400 / 410)])
def test_a_lone_input_is_pulled_towards_0_less_with_more_rows(n, shrink):
    """Weight = sum(z (y - mean y)) / (n + alpha) on the scaled input z: with 28 rows about a
    quarter smaller than without the pull, with 400 about 2 % (scope 4)."""
    rng = np.random.default_rng(n)
    x = rng.normal(0, 3, n)
    y = 2 * x + rng.normal(0, 1, n)
    fitted = ridge.fit(_rows(x, y), ("x",))
    z = (x - x.mean()) / x.std()
    unpulled = float(np.sum(z * (y - y.mean())) / n)
    assert fitted.weights()["x"] == pytest.approx(unpulled * shrink)


def test_fill_uses_training_medians_and_empty_or_flat_inputs_get_no_weight():
    y = np.array([1.0, 2.0, 3.0, 4.0, 5.0])
    x = np.array([1.0, np.nan, 3.0, 10.0, np.nan])
    rows = _rows(x, y, empty=np.nan, flat=4.0)
    fitted = ridge.fit(rows, ("x", "empty", "flat"))
    fill = fitted.pipeline.named_steps["fill"]
    assert fill.statistics_.tolist() == [3.0, 0.0, 4.0]  # the median of 1, 3, 10; empty is 0
    assert fitted.weights()["empty"] == 0.0 and fitted.weights()["flat"] == 0.0
    test = _rows(np.array([np.nan]), np.array([0.0]), empty=np.nan, flat=4.0)
    as_median = _rows(np.array([3.0]), np.array([0.0]), empty=0.0, flat=4.0)
    assert fitted.predict(test) == pytest.approx(fitted.predict(as_median))


def test_ratings_are_held_within_0_to_10_and_hrv_scores_are_not():
    rows = _rows(np.arange(10.0), np.arange(10.0) * 3)
    far = _rows(np.array([40.0, -40.0]), np.zeros(2))
    assert ridge.fit(rows, ("x",), RATING.clip).predict(far).tolist() == [10.0, 0.0]
    unclipped = ridge.fit(rows, ("x",), HRV_SCORE.clip).predict(far)
    assert unclipped[0] > 10 and unclipped[1] < 0


# --- weeks and windows (section 7) ----------------------------------------------------------------


def test_the_first_test_week_is_the_first_monday_after_28_rows():
    monday = md.day("2026-03-02")
    on_monday = pd.date_range(end=monday, periods=28, freq="D")  # the 28th row is a Monday
    assert wf.first_test_week(on_monday) == md.day("2026-03-09")
    on_sunday = pd.date_range(end=md.day("2026-03-01"), periods=28, freq="D")
    assert wf.first_test_week(on_sunday) == monday
    assert wf.first_test_week(on_sunday[1:]) is None


def test_a_week_is_tested_only_once_its_sunday_has_passed():
    dates = pd.date_range(end=md.day("2026-03-01"), periods=28, freq="D")  # first: 2 Mar
    assert wf.test_weeks(dates, md.day("2026-03-08")) == []  # Sunday 8 Mar is today
    assert wf.test_weeks(dates, md.day("2026-03-09")) == [md.day("2026-03-02")]
    assert len(wf.test_weeks(dates, md.day("2026-03-22"))) == 2


def test_t2_windows_split_at_the_note():
    assert T2_HISTORY_LAST == md.day("2026-11-02") and T2_FORWARD_FROM == md.day("2026-11-09")
    history, forward = wf.windows_of(HRV_SCORE)
    assert wf.in_window(history, md.day("2026-11-02")) and not wf.in_window(
        history, md.day("2026-11-09")
    )
    assert wf.in_window(forward, md.day("2026-11-09")) and not wf.in_window(
        forward, md.day("2026-11-02")
    )
    assert [w.w for w in (*wf.windows_of(RATING), history, forward)] == [1, 2, 3]
    assert history.closed and not forward.closed


# --- the walk-forward -----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def athlete() -> Tables:
    return md.athlete(seed=5, days=200, start="2026-01-05")


TODAY = md.day("2026-07-27")  # a Monday: the week of 20 Jul is finished


@pytest.fixture(scope="module")
def result(athlete) -> wf.WalkForward:
    return wf.walk_forward(RATING, athlete, TODAY)


def test_every_fit_sees_only_rows_before_its_monday(result):
    assert result.fits
    for monday, without, with_food in result.fits:
        for fitted in (without, with_food):
            assert fitted.training_dates.max() < monday
            assert len(fitted.training_dates) == (result.rows["date"] < monday).sum()


def test_fill_values_and_scaling_come_from_the_training_rows_only(result):
    monday, without, _ = result.fits[3]
    training = result.rows[result.rows["date"] < monday]
    matrix = training[list(RATING.inputs)].to_numpy(dtype="float64")
    medians = np.nanmedian(matrix, axis=0)
    fill = without.pipeline.named_steps["fill"]
    np.testing.assert_allclose(fill.statistics_, np.where(np.isnan(medians), 0.0, medians))
    filled = np.where(np.isnan(matrix), fill.statistics_, matrix)
    np.testing.assert_allclose(without.pipeline.named_steps["scale"].mean_, filled.mean(axis=0))


def test_each_test_row_is_predicted_once_by_the_fits_before_its_week(result):
    predictions = result.predictions
    assert predictions["date"].is_unique
    first = result.weeks[0]
    tested = result.rows[(result.rows["date"] >= first) & (result.rows["date"] < TODAY)]
    assert list(predictions["date"]) == list(tested["date"])
    for monday, without, _ in result.fits:
        week = predictions[predictions["week"] == monday]
        rows = result.rows[result.rows["date"].isin(week["date"])]
        np.testing.assert_allclose(week["without_food"], without.predict(rows))
    assert predictions[["usual", "yesterday", "without_food", "with_food"]].notna().all().all()


def test_later_rows_never_change_earlier_predictions(athlete, result):
    """Rows of a week and after it change: every earlier week's predictions stay the same."""
    cut = result.weeks[5]
    frames = {name: frame.copy() for name, frame in athlete.frames.items()}
    journal = frames["journal_morning"]
    late = (journal["entry_date"] >= cut).to_numpy()
    journal.loc[late, "recovery"] = 10
    baseline = frames["recovery_baseline"]
    baseline.loc[(baseline["date"] >= cut).to_numpy(), "score"] = 9.0
    changed = wf.walk_forward(RATING, Tables(frames=frames), TODAY)
    keep = result.predictions["week"] < cut
    pd.testing.assert_frame_equal(
        result.predictions[keep].reset_index(drop=True),
        changed.predictions[changed.predictions["week"] < cut].reset_index(drop=True),
    )
    assert (changed.predictions[changed.predictions["week"] >= cut]["target"] == 10).all()
    assert (result.predictions[~keep]["target"] != 10).any()


def test_without_food_skips_the_food_model(athlete):
    found = wf.walk_forward(RATING, athlete, TODAY, with_food=False)
    assert found.predictions["with_food"].isna().all()
    assert all(food is None for _, _, food in found.fits)


def test_too_few_rows_give_no_test_week():
    tables = md.athlete(seed=1, days=27, start="2026-01-05")
    found = wf.walk_forward(RATING, tables, md.day("2026-06-01"))
    assert found.first_week is None and found.weeks == () and found.predictions.empty
