import pandas as pd

from coach.validate.checks import validation_report


def _daily(**columns) -> pd.DataFrame:
    dates = pd.date_range("2026-01-01", periods=3, freq="D")
    return pd.DataFrame({"calendar_date": dates, **columns})


def _activities(rows: list[dict]) -> pd.DataFrame:
    df = pd.DataFrame(rows)
    df["start_utc"] = pd.to_datetime(df["start_utc"], utc=True, format="ISO8601")
    df["end_utc"] = df["start_utc"] + pd.to_timedelta(df["duration_s"], "s")
    for column in ("distance_m", "avg_hr_bpm", "max_hr_bpm", "elevation_gain_m"):
        df[column] = df.get(column, pd.Series(dtype="float64"))
    return df


def _checks(report: pd.DataFrame) -> set[tuple[str, str, str]]:
    return set(zip(report["check"], report["key"], report["column"], strict=True))


def test_flags_missing_and_implausible_wellness():
    daily = _daily(
        rhr_bpm=pd.array([50, None, 140], dtype="Int64"),
        sleep_s=pd.array([25000, 70000, 25000], dtype="Int64"),
    )
    report = validation_report(daily, _empty_activities())
    checks = _checks(report)
    assert ("missing", "", "rhr_bpm") in checks
    assert ("implausible", "2026-01-03", "rhr_bpm") in checks
    assert ("implausible", "2026-01-02", "sleep_s") in checks


def _empty_activities() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "activity_id": pd.array([], dtype="Int64"),
            "activity_type": pd.array([], dtype="string"),
            "start_utc": pd.to_datetime(pd.Series([], dtype="object"), utc=True),
            "end_utc": pd.to_datetime(pd.Series([], dtype="object"), utc=True),
            "duration_s": pd.Series([], dtype="float64"),
        }
    )


def test_flags_activity_problems():
    activities = _activities(
        [
            {
                "activity_id": 1,
                "activity_type": "running",
                "start_utc": "2026-01-01 06:00",
                "duration_s": 3600,
                "max_hr_bpm": 240.0,
                "distance_m": 10000.0,
            },
            {
                "activity_id": 2,
                "activity_type": "running",
                "start_utc": "2026-01-01 06:00:30",
                "duration_s": 3600,
                "distance_m": 10000.0,
            },
            {
                "activity_id": 3,
                "activity_type": "cycling",
                "start_utc": "2026-01-01 06:30",
                "duration_s": 1800,
                "distance_m": -5.0,
            },
            {
                "activity_id": 4,
                "activity_type": None,
                "start_utc": "2026-01-02 06:00",
                "duration_s": 600,
            },
        ]
    )
    checks = _checks(validation_report(_daily(), activities))
    assert ("implausible", "1", "max_hr_bpm") in checks
    assert ("duplicate", "2", "start_utc") in checks
    assert ("overlap", "3", "start_utc") in checks
    assert ("implausible", "3", "distance_m") in checks
    assert ("missing_field", "4", "activity_type") in checks


def test_clean_data_has_no_issues():
    daily = _daily(rhr_bpm=pd.array([50, 51, 49], dtype="Int64"))
    activities = _activities(
        [
            {
                "activity_id": 1,
                "activity_type": "running",
                "start_utc": "2026-01-01 06:00",
                "duration_s": 3600,
                "distance_m": 10000.0,
            }
        ]
    )
    assert validation_report(daily, activities).empty
