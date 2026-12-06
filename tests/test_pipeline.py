"""End-to-end: fetch from a fake API → raw store → rebuild → processed tables."""

import shutil
from datetime import date, datetime

import pandas as pd

from coach.features.nutrition import NUTRITION_FEATURE_COLUMNS
from coach.ingest.garmin_api.endpoints import ACTIVITY_PAGE_SIZE
from coach.ingest.garmin_api.fetch import utc_now_iso
from coach.ingest.macrofactor.importer import import_exports
from coach.pipeline import REPORT_NAME, rebuild, rebuild_features, recovery_report, summarize
from coach.storage.catalog import Catalog
from coach.storage.raw_store import RawStore
from coach.transform.macrofactor import NUTRITION_COLUMNS
from tests.conftest import FakeGarmin, activity, summary
from tests.test_macrofactor import NAME, food_log, set_row, workout_log

START, END = date(2026, 9, 1), date(2026, 10, 10)  # 40 days: forces multiple sleep/HRV chunks
GAP = date(2026, 9, 15)


def _populated() -> FakeGarmin:
    fake = FakeGarmin()
    fake.fill(START, END, skip={GAP})
    fake.summaries[date(2026, 9, 20)] = summary(date(2026, 9, 20), includes_wellness=False)
    fake.summaries[date(2026, 9, 21)] = summary(date(2026, 9, 21), rhr=None)
    fake.sleeps[date(2026, 9, 22)]["sleepTimeSeconds"] = 0
    fake.activities = [
        activity(1, datetime(2026, 9, 2, 6, 0)),
        activity(2, datetime(2026, 9, 5, 16, 0), type_key="strength_training", duration_s=2700),
    ]
    return fake


def _catalog(settings) -> Catalog:
    return Catalog(settings.catalog_path)


def test_fetch_and_rebuild_produces_one_row_per_date(settings, make_fetcher):
    fake = _populated()
    make_fetcher(fake).fetch_range(START, END)
    with _catalog(settings) as catalog:
        result = rebuild(settings, catalog)

    daily = result.daily_wellness
    assert len(daily) == (END - START).days + 1
    assert daily["calendar_date"].is_unique
    gap = daily[daily["calendar_date"] == pd.Timestamp(GAP)].iloc[0]
    assert gap.drop("calendar_date").isna().all()


def test_unrequested_dates_have_no_rows(settings, make_fetcher):
    """Sparse requests (like the history probe) must not create empty rows in between."""
    fake = FakeGarmin()
    fake.fill(date(2020, 10, 29), date(2020, 10, 29))
    fake.fill(date(2026, 10, 1), date(2026, 10, 3))
    fetcher = make_fetcher(fake)
    fetcher.fetch_range(date(2020, 10, 29), date(2020, 10, 29))
    fetcher.fetch_range(date(2024, 4, 29), date(2024, 4, 29))  # requested, no data
    fetcher.fetch_range(date(2026, 10, 1), date(2026, 10, 3))
    with _catalog(settings) as catalog:
        daily = rebuild(settings, catalog).daily_wellness

    assert [d.date().isoformat() for d in daily["calendar_date"]] == [
        "2020-10-29",
        "2024-04-29",
        "2026-10-01",
        "2026-10-02",
        "2026-10-03",
    ]
    empty = daily[daily["calendar_date"] == pd.Timestamp("2024-04-29")].iloc[0]
    assert empty.drop("calendar_date").isna().all()


def test_missing_metrics_are_null_never_zero(settings, make_fetcher):
    make_fetcher(_populated()).fetch_range(START, END)
    with _catalog(settings) as catalog:
        daily = rebuild(settings, catalog).daily_wellness.set_index("calendar_date")

    no_wellness = daily.loc[pd.Timestamp("2026-09-20")]
    assert pd.isna(no_wellness["rhr_bpm"]) and pd.isna(no_wellness["steps"])
    assert pd.isna(daily.loc[pd.Timestamp("2026-09-21"), "rhr_bpm"])
    assert pd.isna(daily.loc[pd.Timestamp("2026-09-22"), "sleep_s"])
    assert daily.loc[pd.Timestamp("2026-09-23"), "rhr_bpm"] == 50
    assert daily.loc[pd.Timestamp("2026-09-23"), "hrv_last_night_avg"] == 60


def test_requests_stay_within_documented_ranges(settings, make_fetcher):
    fake = _populated()
    make_fetcher(fake).fetch_range(START, END)
    by_path: dict[str, int] = {}
    for request in fake.requests:
        key = request.url.path.split("/")[1]
        by_path[key] = by_path.get(key, 0) + 1
        q = request.url.params
        if "sleep" in request.url.path:
            span = date.fromisoformat(q["endDate"]) - date.fromisoformat(q["startDate"])
            assert span.days + 1 <= 31
    assert by_path["usersummary-service"] == 1  # 40 days < 1 year
    assert by_path["sleep-service"] == 2  # 31 + 9
    assert by_path["hrv-service"] == 2  # 28 + 12


def test_activities_table_keeps_utc_and_local_time(settings, make_fetcher):
    make_fetcher(_populated()).fetch_range(START, END)
    with _catalog(settings) as catalog:
        activities = rebuild(settings, catalog).activities

    assert list(activities["activity_id"]) == [1, 2]
    run = activities.iloc[0]
    assert run["start_utc"] == pd.Timestamp("2026-09-02 06:00", tz="UTC")
    assert run["start_local"] == pd.Timestamp("2026-09-02 07:00")
    assert run["utc_offset_min"] == 60
    assert run["distance_m"] == 10000.0


def test_activity_paging(settings, make_fetcher):
    fake = FakeGarmin()
    fake.activities = [
        activity(i, datetime(2026, 1, 1) + pd.Timedelta(hours=3 * i))
        for i in range(ACTIVITY_PAGE_SIZE + 5)
    ]
    make_fetcher(fake).fetch_range(date(2026, 1, 1), date(2026, 3, 1))
    with _catalog(settings) as catalog:
        assert len(rebuild(settings, catalog).activities) == ACTIVITY_PAGE_SIZE + 5


def test_refetch_identical_data_adds_no_raw_files(settings, make_fetcher):
    fake = _populated()
    fetcher = make_fetcher(fake)
    first = fetcher.fetch_range(START, END)
    files_before = sorted(settings.raw_dir.rglob("*.json"))
    second = fetcher.fetch_range(START, END)
    assert first.new_objects > 0
    assert second.new_objects == 0
    assert sorted(settings.raw_dir.rglob("*.json")) == files_before


def test_changed_data_becomes_new_snapshot_and_latest_wins(settings, make_fetcher):
    fake = _populated()
    times = iter(f"2026-10-11T00:00:{s:02d}" for s in range(60))
    fetcher = make_fetcher(fake, now=lambda: next(times))
    fetcher.fetch_range(START, END)
    files_before = set(settings.raw_dir.rglob("*.json"))

    fake.summaries[date(2026, 9, 23)] = summary(date(2026, 9, 23), rhr=55)
    fetcher.fetch_range(date(2026, 9, 23), date(2026, 9, 23))

    assert len(set(settings.raw_dir.rglob("*.json")) - files_before) >= 1
    with _catalog(settings) as catalog:
        daily = rebuild(settings, catalog).daily_wellness.set_index("calendar_date")
    assert daily.loc[pd.Timestamp("2026-09-23"), "rhr_bpm"] == 55
    assert daily.loc[pd.Timestamp("2026-09-24"), "rhr_bpm"] == 50


def test_rebuild_reproduces_identical_parquet(settings, make_fetcher):
    make_fetcher(_populated()).fetch_range(START, END)
    with _catalog(settings) as catalog:
        rebuild(settings, catalog)
        first = {p.name: p.read_bytes() for p in settings.processed_dir.glob("*.parquet")}
        shutil.rmtree(settings.processed_dir)
        rebuild(settings, catalog)
    second = {p.name: p.read_bytes() for p in settings.processed_dir.glob("*.parquet")}
    assert set(first) == {
        "daily_wellness.parquet",
        "activities.parquet",
        "activity_workouts.parquet",  # M9: the workout done per activity
        "fit_files.parquet",
        "activity_records.parquet",
        "activity_laps.parquet",
        "strength_sets.parquet",
        "validation_report.parquet",
        "coverage.parquet",
        "daily_nutrition.parquet",
        "mf_workouts.parquet",
        "mf_muscle_sets.parquet",
        "mf_sets.parquet",
        "body_weight.parquet",
        "daily_body_weight.parquet",
        "session_load.parquet",
        "daily_load.parquet",
        "daily_flags.parquet",
        "recovery_baseline.parquet",
        "daily_recovery.parquet",
        "nutrition_features.parquet",  # M10: empty without a food log
        "weight_features.parquet",
        "nutrition_export_changes.parquet",
    }
    assert first == second


def test_intake_columns_live_only_in_the_two_nutrition_tables(settings, make_fetcher, tmp_path):
    """M10 acceptance 5: food stays where it is (D12-D14), whatever else the rebuild writes."""
    make_fetcher(_populated()).fetch_range(START, END)
    food = food_log(
        tmp_path / f"{NAME}.xlsx",
        macros=[("2026-09-01", 2500, 80, 300, 150), ("2026-09-02", 2400, 70, 280, 140)],
        alcohol=[("2026-09-02", 20.0)],
        weights=[("2026-09-01", 80.0, None)],
        expenditure=[("2026-09-01", 2900.0), ("2026-09-02", 2950.0)],
    )
    workouts = workout_log(tmp_path / f"{NAME}.csv", [set_row(day="2026-09-01")])
    with _catalog(settings) as catalog:
        import_exports([food, workouts], RawStore(settings.raw_dir), catalog, utc_now_iso)
        result = rebuild(settings, catalog)
    assert len(result.nutrition_features) == 2 and len(result.weight_features) == 1
    intake = set(NUTRITION_COLUMNS) | set(NUTRITION_FEATURE_COLUMNS)
    intake -= {"date", "export_ts"}
    owners = {"daily_nutrition.parquet", "nutrition_features.parquet"}
    for path in settings.processed_dir.glob("*.parquet"):
        columns = set(pd.read_parquet(path).columns)
        if path.name in ("activities.parquet", "activity_laps.parquet"):
            columns.discard("calories_kcal")  # Garmin's energy burned in an activity, not intake
        if path.name not in owners:
            assert not columns & intake, (path.name, columns & intake)
        if path.name != "daily_nutrition.parquet":
            assert "expenditure_kcal" not in columns, path.name


def test_rebuild_with_no_data(settings):
    with _catalog(settings) as catalog:
        result = rebuild(settings, catalog)
    assert result.daily_wellness.empty and result.activities.empty


def test_rebuild_features_alone_matches_full_rebuild(settings, make_fetcher):
    """The journal-sync path (features only, from Parquet) gives the same tables and report."""
    make_fetcher(_populated()).fetch_range(START, END)
    with _catalog(settings) as catalog:
        rebuild(settings, catalog)
    names = [
        "session_load.parquet",
        "daily_load.parquet",
        "daily_flags.parquet",
        "recovery_baseline.parquet",
        "daily_recovery.parquet",
        REPORT_NAME,
    ]
    first = {n: (settings.processed_dir / n).read_bytes() for n in names}
    assert rebuild_features(settings) is not None
    second = {n: (settings.processed_dir / n).read_bytes() for n in names}
    assert first == second
    text = summarize(settings)
    assert "session_load:" in text and "recovery per metric and era" in text
    assert "Recovery." in recovery_report(settings)


def test_recovery_report_before_any_rebuild(settings):
    assert "No recovery data" in recovery_report(settings)
