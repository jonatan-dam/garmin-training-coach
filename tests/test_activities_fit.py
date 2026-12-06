"""M3: activity details, FIT downloads, local FIT import, and FIT-derived tables."""

import shutil
from datetime import UTC, date, datetime

import pandas as pd
import pytest

from coach.ingest.fit_files.decode import activity_payloads, decode
from coach.ingest.fit_files.importer import import_files
from coach.pipeline import rebuild
from coach.storage.catalog import Catalog
from coach.storage.raw_store import RawStore
from tests.conftest import FakeGarmin, activity, activity_details, fit_file, zipped

RUN_START = datetime(2026, 10, 2, 6, 0)
LIFT_START = datetime(2026, 10, 3, 17, 0)
DAY_FROM, DAY_TO = date(2026, 10, 1), date(2026, 10, 7)

BENCH = {
    "start_time": datetime(2026, 10, 3, 17, 0, 1, tzinfo=UTC),
    "timestamp": datetime(2026, 10, 3, 17, 0, 1, tzinfo=UTC),
    "duration": 30.5,
    "repetitions": 8,
    "weight": 62.5,
    "set_type": "active",
    "category": ["bench_press"],
    "category_subtype": [1],
}
REST = {
    "start_time": datetime(2026, 10, 3, 17, 0, 2, tzinfo=UTC),
    "timestamp": datetime(2026, 10, 3, 17, 0, 2, tzinfo=UTC),
    "duration": 90.0,
    "set_type": "rest",
}


def _fake() -> FakeGarmin:
    fake = FakeGarmin()
    fake.activities = [
        activity(1, RUN_START),
        activity(2, LIFT_START, type_key="strength_training", duration_s=2700),
        activity(3, datetime(2026, 10, 4, 7, 0)),  # deleted in Connect: details and file 404
    ]
    fake.details = {1: activity_details(1, rpe=50, feel=75), 2: activity_details(2, totalSets=2)}
    fake.files = {
        1: zipped({"1_ACTIVITY.fit": fit_file(RUN_START, serial=11)}),
        2: zipped({"2_ACTIVITY.fit": fit_file(LIFT_START, serial=11, sets=[BENCH, REST])}),
    }
    return fake


def _fetch_all(fetcher, ids=(1, 2, 3)):
    fetcher.fetch_range(DAY_FROM, DAY_TO)
    return fetcher.fetch_activities(ids)


def _rebuild(settings):
    with Catalog(settings.catalog_path) as catalog:
        return rebuild(settings, catalog)


def _import(settings, paths):
    with Catalog(settings.catalog_path) as catalog:
        return import_files(paths, RawStore(settings.raw_dir), catalog, lambda: "2026-10-30T00:00")


# --- Fetching ------------------------------------------------------------------------------


def test_each_activity_is_fetched_once(settings, make_fetcher):
    fake = _fake()
    fetcher = make_fetcher(fake)
    first = _fetch_all(fetcher)
    assert first.requests == 9  # 3 activities x (details, workouts, file)

    before = len(fake.requests)
    second = fetcher.fetch_activities([1, 2, 3])
    assert second.requests == 0 and len(fake.requests) == before  # 404s are final too


def test_downloaded_zip_is_stored_byte_identical(settings, make_fetcher):
    fake = _fake()
    _fetch_all(make_fetcher(fake))
    stored = sorted((settings.raw_dir / "garmin_api" / "activity_file").rglob("*.zip"))
    assert sorted(p.read_bytes() for p in stored) == sorted(fake.files.values())


def test_activity_details_merge_into_activities(settings, make_fetcher):
    _fetch_all(make_fetcher(_fake()), ids=(1, 2))
    activities = _rebuild(settings).activities.set_index("activity_id")

    run, lift, deleted = activities.loc[1], activities.loc[2], activities.loc[3]
    assert run["has_details"] and run["self_eval_rpe_raw"] == 50
    assert run["self_eval_feel_raw"] == 75
    assert run["watch_rpe"] == 5 and run["watch_feel"] == 4  # 50 → RPE 5; 75 → "strong"
    assert lift["has_details"] and lift["strength_total_sets"] == 2
    # Missing self-evaluation stays null, never 0.
    assert pd.isna(lift["self_eval_rpe_raw"]) and pd.isna(lift["self_eval_feel_raw"])
    assert not deleted["has_details"] and pd.isna(deleted["self_eval_rpe_raw"])


@pytest.mark.parametrize(
    "raw_rpe, raw_feel, rpe, feel",
    [
        (30, 0, 3, 1),  # verified on the watch 2026-10-30: RPE 3, feel "very weak"
        (10, 100, 1, 5),
        (100, 50, 10, 3),
        (35, 30, None, None),  # off the scale: left unconverted and flagged
    ],
)
def test_watch_rpe_and_feel_scales(settings, make_fetcher, raw_rpe, raw_feel, rpe, feel):
    fake = _fake()
    fake.details[1] = activity_details(1, rpe=raw_rpe, feel=raw_feel)
    _fetch_all(make_fetcher(fake), ids=(1,))
    result = _rebuild(settings)
    run = result.activities.set_index("activity_id").loc[1]

    assert run["self_eval_rpe_raw"] == raw_rpe and run["self_eval_feel_raw"] == raw_feel
    assert pd.isna(run["watch_rpe"]) if rpe is None else run["watch_rpe"] == rpe
    assert pd.isna(run["watch_feel"]) if feel is None else run["watch_feel"] == feel
    flagged = set(result.report.loc[result.report["check"] == "unexpected_code", "column"])
    assert flagged == (set() if rpe else {"self_eval_rpe_raw", "self_eval_feel_raw"})


# --- FIT tables ----------------------------------------------------------------------------


def test_fit_tables_from_downloads(settings, make_fetcher):
    _fetch_all(make_fetcher(_fake()))
    fit = _rebuild(settings).fit

    assert list(fit.files["activity_id"]) == [1, 2]
    assert set(fit.files["origin"]) == {"api"}
    run = fit.records[fit.records["activity_id"] == 1]
    assert len(run) == 5
    assert run["time_utc"].iloc[0] == pd.Timestamp("2026-10-02 06:00", tz="UTC")
    assert run["heart_rate_bpm"].iloc[0] == 140 and run["speed_m_s"].iloc[0] == 3.0
    assert len(fit.laps) == 2 and fit.laps["distance_m"].iloc[0] == 15.0


def test_processed_records_have_no_position(settings, make_fetcher):
    _fetch_all(make_fetcher(_fake()))
    fit = _rebuild(settings).fit
    for table in (fit.files, fit.records, fit.laps, fit.sets):
        assert not [c for c in table.columns if "lat" in c or "long" in c]


def test_strength_sets_with_units_and_names(settings, make_fetcher):
    _fetch_all(make_fetcher(_fake()))
    sets = _rebuild(settings).fit.sets

    assert list(sets["activity_id"]) == [2, 2]  # the run has no set messages: no rows
    bench, rest = sets.iloc[0], sets.iloc[1]
    assert bench["set_type"] == "active" and bench["repetitions"] == 8
    assert bench["weight_kg"] == 62.5
    assert bench["exercise_category"] == "bench_press"
    assert bench["exercise_name"] == "barbell_bench_press"  # from the SDK profile
    assert rest["set_type"] == "rest"
    assert pd.isna(rest["repetitions"]) and pd.isna(rest["weight_kg"])  # null, not 0


def test_workouts_done_become_a_table_of_names(settings, make_fetcher):
    """M9 scope item 5: the name of the workout done per activity, from the spec's
    ActivityWorkoutDTO. No workout and a deleted activity give no rows."""
    fake = _fake()
    fake.workouts = {
        1: [
            {
                "index": 0,
                "workoutName": "Easy (HR cap)",
                "sport": "RUNNING",
                "manufacturer": "GARMIN",
                "workoutPhrase": "AEROBIC_BASE",
                "steps": [{"stepType": "INTERVAL"}],
            }
        ],
        2: [],
    }
    _fetch_all(make_fetcher(fake))
    result = _rebuild(settings)
    table = pd.read_parquet(settings.processed_dir / "activity_workouts.parquet")
    assert table.to_dict("records") == [
        {
            "activity_id": 1,
            "workout_index": 0,
            "workout_name": "Easy (HR cap)",
            "sport": "RUNNING",
            "workout_phrase": "AEROBIC_BASE",
        }
    ]
    assert list(table.columns) == list(result.activity_workouts.columns)
    assert "steps" not in table.columns  # the planned steps stay raw


def test_workouts_parser_takes_index_from_position_when_missing():
    from coach.transform.garmin import parse_activity_workouts

    rows = parse_activity_workouts([{"workoutName": "A"}, {"workoutName": "B", "index": 5}], 9)
    assert [(r["activity_id"], r["workout_index"], r["workout_name"]) for r in rows] == [
        (9, 0, "A"),
        (9, 5, "B"),
    ]
    assert parse_activity_workouts("", 9) == [] and parse_activity_workouts(None, 9) == []


def test_rebuild_reproduces_identical_fit_tables(settings, make_fetcher):
    _fetch_all(make_fetcher(_fake()))
    _import(settings, [_write(settings, "extra.fit", fit_file(datetime(2026, 10, 5, 9), serial=7))])
    _rebuild(settings)
    first = {p.name: p.read_bytes() for p in settings.processed_dir.glob("*.parquet")}
    shutil.rmtree(settings.processed_dir)
    _rebuild(settings)
    second = {p.name: p.read_bytes() for p in settings.processed_dir.glob("*.parquet")}
    assert first == second


# --- Local import --------------------------------------------------------------------------


def _write(settings, name: str, data: bytes):
    path = settings.inbox_dir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_local_import_is_byte_identical_and_idempotent(settings):
    data = fit_file(RUN_START)
    path = _write(settings, "run.fit", data)
    stats = _import(settings, [path])
    assert stats.imported == ["run.fit"]
    stored = list((settings.raw_dir / "fit_files").rglob("*.fit"))
    assert [p.read_bytes() for p in stored] == [data]

    files_before = sorted(settings.raw_dir.rglob("*"))
    again = _import(settings, [path])
    assert again.imported == [] and again.already_imported == ["run.fit"]
    assert sorted(settings.raw_dir.rglob("*")) == files_before
    with Catalog(settings.catalog_path) as catalog:
        assert len(list(catalog.fetches("fit_files", "local"))) == 1


def test_import_folder_accepts_fit_and_zip_and_rejects_others(settings):
    _write(settings, "a.fit", fit_file(RUN_START, serial=1))
    _write(settings, "sub/b.zip", zipped({"b.fit": fit_file(LIFT_START, serial=2)}))
    _write(settings, "notes.fit", b"not a fit file")
    _write(settings, "monitor.fit", fit_file(RUN_START, serial=3, file_type="monitoring_b"))
    _write(settings, "readme.txt", b"ignored: not .fit or .zip")
    stats = _import(settings, [settings.inbox_dir])
    assert sorted(stats.imported) == ["a.fit", "b.zip"]
    assert sorted(stats.rejected) == ["monitor.fit", "notes.fit"]


def test_api_download_and_local_import_are_one_activity(settings, make_fetcher):
    fake = _fake()
    _fetch_all(make_fetcher(fake))
    # The same recording exported locally: different container (plain .fit), same file_id.
    _import(settings, [_write(settings, "run.fit", fit_file(RUN_START, serial=11))])
    fit = _rebuild(settings).fit

    assert len(fit.files) == 2  # the run and the lift, each once
    assert list(fit.files["origin"]) == ["api", "api"]
    assert len(fit.records[fit.records["activity_id"] == 1]) == 5


def test_local_file_is_linked_to_activity_by_start_time(settings, make_fetcher):
    fake = _fake()
    fake.files = {}  # nothing downloadable
    _fetch_all(make_fetcher(fake))
    _import(settings, [_write(settings, "run.fit", fit_file(RUN_START.replace(second=20)))])
    _import(settings, [_write(settings, "other.fit", fit_file(datetime(2026, 9, 1), serial=9))])
    result = _rebuild(settings)

    files = result.fit.files.set_index("serial_number")
    assert files.loc[3_900_000_001, "activity_id"] == 1
    assert files.loc[3_900_000_001, "origin"] == "local"
    assert pd.isna(files.loc[9, "activity_id"])
    assert "fit_without_activity" in set(result.report["check"])


def test_truncated_download_is_kept_and_flagged(settings, make_fetcher):
    fake = _fake()
    fake.files[1] = zipped({"r.fit": fit_file(RUN_START, serial=11)[:-40]})
    _fetch_all(make_fetcher(fake))
    result = _rebuild(settings)
    assert len(result.fit.records[result.fit.records["activity_id"] == 1]) == 5
    assert "decode_error" in set(result.report["check"])


def test_zip_with_several_fit_files_and_corrupt_input():
    two = zipped({"a.fit": fit_file(RUN_START, serial=1), "b.fit": fit_file(LIFT_START, serial=2)})
    assert [a.file_id["serial_number"] for a in activity_payloads(two)] == [1, 2]
    truncated = decode(fit_file(RUN_START)[:-40])  # cut inside the last message
    assert truncated is not None and truncated.errors == 1 and len(truncated.records) == 5
    assert activity_payloads(b"PK\x03\x04 broken zip") == []


# --- Validation ----------------------------------------------------------------------------


def _report_checks(report: pd.DataFrame) -> set[tuple[str, str, str]]:
    return set(zip(report["check"], report["key"], report["column"], strict=True))


def test_validation_flags_fit_issues(settings, make_fetcher):
    fake = _fake()
    fake.activities.append(activity(4, datetime(2026, 10, 5, 6, 0)))
    fake.activities.append(activity(5, datetime(2026, 10, 6, 6, 0)))
    fake.details[4] = activity_details(4)  # details but no file → no_fit_file
    fake.details[5] = activity_details(5)
    fake.details[5]["metadataDTO"]["manualActivity"] = True  # manual: no file expected
    fake.files[1] = zipped({"r.fit": fit_file(RUN_START, serial=11, heart_rate=250, speed=55.0)})
    # The lift's FIT file runs two hours past the activity's 45 minutes.
    fake.files[2] = zipped({"l.fit": fit_file(LIFT_START.replace(hour=19), serial=12)})
    _fetch_all(make_fetcher(fake), ids=(1, 2, 3, 4, 5))
    checks = _report_checks(_rebuild(settings).report)

    assert ("no_fit_file", "4", "") in checks
    assert not any(c[0] == "no_fit_file" and c[1] in {"3", "5"} for c in checks)
    assert ("implausible", "1", "heart_rate_bpm") in checks
    assert ("implausible", "1", "speed_m_s") in checks
    assert ("outside_activity_window", "2", "time_utc") in checks


@pytest.mark.parametrize("missing", ["files", "details"])
def test_summary_reports_coverage(settings, make_fetcher, missing):
    from coach.pipeline import summarize

    fake = _fake()
    setattr(fake, missing, {})
    _fetch_all(make_fetcher(fake))
    _rebuild(settings)
    out = summarize(settings)
    if missing == "files":
        assert "with details 2/3, with FIT file 0/3, with watch RPE 1/3" in out
    else:
        assert "with details 0/3, with FIT file 2/3, with watch RPE 0/3" in out
    assert "fit_files:" in out and "strength_sets:" in out
