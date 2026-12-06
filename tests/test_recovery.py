"""M7 recovery baselines, levels, context and report. All inputs are synthetic."""

from __future__ import annotations

import re

import numpy as np
import pandas as pd
import pytest

from coach.analysis.deviations import FOOTER, recovery_summary, render_recovery
from coach.features.config import LoadConfigError, RecoveryConfig, recovery_config_from
from coach.features.daily import DAILY_COLUMNS
from coach.features.flags import FLAG_COLUMNS
from coach.features.recovery import (
    BASELINE_COLUMNS,
    DAILY_RECOVERY_COLUMNS,
    build_recovery,
    era_by_date,
    partial_dates,
)
from coach.transform import fit, garmin

START = pd.Timestamp("2026-01-01")
SMALL = RecoveryConfig(baseline_days=10, baseline_min_values=5)
WELLNESS_COLUMNS = {"calendar_date": "datetime64[us]"} | garmin.DAILY_SUMMARY_COLUMNS
WELLNESS_COLUMNS |= garmin.SLEEP_COLUMNS | garmin.HRV_COLUMNS


def wellness(days: int, **series) -> pd.DataFrame:
    """Default values vary a little, so every metric has a spread above its minimum."""
    dates = pd.date_range(START, periods=days, freq="D")
    wobble = np.array([0, 4, -4, 8, -8, 2, -2, 6, -6, 1])[np.arange(days) % 10]
    values = {
        "calendar_date": dates,
        "hrv_last_night_avg": 60 + wobble,
        "rhr_bpm": 55 + wobble // 2,
        "sleep_s": 25000 + wobble * 500,
        "stress_avg": 30 + wobble,
        "body_battery_max": 80 + wobble,
    }
    df = pd.DataFrame(values)
    for name, override in series.items():
        df[name] = override
    return df.reindex(columns=list(WELLNESS_COLUMNS)).astype(WELLNESS_COLUMNS)


def empty(columns: dict[str, str]) -> pd.DataFrame:
    return pd.DataFrame(columns=list(columns)).astype(columns)


def morning_table(rows: list[dict]) -> pd.DataFrame:
    defaults = {
        "recovery": 6,
        "sleep_quality": 3,
        "fatigue": 3,
        "soreness": 2,
        "stress": 3,
        "illness": "none",
        "saw_garmin_first": "no",
    }
    df = pd.DataFrame([defaults | r for r in rows])
    df["entry_date"] = pd.to_datetime(df["entry_date"])
    return df


NO_MORNING = morning_table([{"entry_date": "2026-01-01"}]).iloc[0:0]


def fit_table(*rows: tuple[str, str]) -> pd.DataFrame:
    data = [{"start_utc": pd.Timestamp(day, tz="UTC"), "product": product} for day, product in rows]
    return pd.DataFrame(data, columns=list(fit.FILE_COLUMNS)).astype(fit.FILE_COLUMNS)


def build(well, *, load=None, flags=None, morning=None, files=None, config=SMALL, fetched=None):
    return build_recovery(
        well,
        empty(DAILY_COLUMNS) if load is None else load,
        empty(FLAG_COLUMNS) if flags is None else flags,
        NO_MORNING if morning is None else morning,
        fit_table() if files is None else files,
        config,
        fetched,
    )


def metric(baseline: pd.DataFrame, name: str) -> pd.DataFrame:
    return baseline[baseline["metric"] == name].set_index("date")


def day(n: int) -> pd.Timestamp:
    return START + pd.Timedelta(days=n)


# --- baseline and score -----------------------------------------------------------------


def test_median_spread_and_score_on_hand_computed_series():
    hrv = [50.0, 54, 58, 62, 66, 40]
    baseline, _, _ = build(wellness(6, hrv_last_night_avg=hrv))
    row = metric(baseline, "hrv_last_night_avg").loc[day(5)]
    assert row["baseline_median"] == 58
    assert row["baseline_n"] == 5
    assert row["baseline_spread"] == pytest.approx(4 * 1.4826)  # distances 8, 4, 0, 4, 8
    assert row["score"] == pytest.approx(18 / (4 * 1.4826))
    assert row["level"] == "large"


def test_minimum_spread_stops_tiny_changes_scoring_high():
    baseline, _, _ = build(wellness(11, rhr_bpm=[55.0] * 10 + [57.0]))
    row = metric(baseline, "rhr_bpm").loc[day(10)]
    assert row["baseline_spread"] == 1.5
    assert row["score"] == pytest.approx(2 / 1.5)
    assert row["level"] == "none"


def test_score_sign_means_worse_for_every_metric():
    baseline, _, _ = build(
        wellness(
            11,
            hrv_last_night_avg=[60.0] * 10 + [40.0],
            rhr_bpm=[55.0] * 10 + [65.0],
            sleep_s=[25000.0] * 10 + [15000.0],
            stress_avg=[30.0] * 10 + [50.0],
        )
    )
    for name in ("hrv_last_night_avg", "rhr_bpm", "sleep_s", "stress_avg"):
        assert metric(baseline, name).loc[day(10), "score"] > 0, name


def test_better_than_usual_gets_a_negative_score_and_no_flag():
    baseline, _, _ = build(wellness(11, hrv_last_night_avg=[60.0] * 10 + [90.0]))
    row = metric(baseline, "hrv_last_night_avg").loc[day(10)]
    assert row["score"] < -1.5 and row["level"] == "none"


def test_minimum_values_rule():
    baseline, _, _ = build(wellness(6, hrv_last_night_avg=[60.0, None, 60, 60, 60, 60]))
    rows = metric(baseline, "hrv_last_night_avg")
    assert rows.loc[day(5), "baseline_n"] == 4
    assert pd.isna(rows.loc[day(5), "baseline_median"]) and pd.isna(rows.loc[day(5), "score"])
    baseline, _, _ = build(wellness(6, hrv_last_night_avg=[60.0] * 6))
    assert metric(baseline, "hrv_last_night_avg").loc[day(5), "baseline_n"] == 5
    assert metric(baseline, "hrv_last_night_avg").loc[day(5), "score"] == 0


def test_window_boundary_drops_the_oldest_day():
    """Window 10: on day 10 the window is days 0–9, on day 11 it is days 1–10."""
    hrv = [100.0] * 6 + [60.0] * 6  # six of days 0–9 are 100, five of days 1–10 are
    baseline, _, _ = build(wellness(12, hrv_last_night_avg=hrv))
    rows = metric(baseline, "hrv_last_night_avg")
    assert rows.loc[day(10), "baseline_n"] == 10 and rows.loc[day(11), "baseline_n"] == 10
    assert rows.loc[day(10), "baseline_median"] == 100
    assert rows.loc[day(11), "baseline_median"] == 80  # midway between the 60s and the 100s


def test_value_never_enters_its_own_baseline():
    well = wellness(30)
    changed = well.copy()
    changed.loc[changed["calendar_date"] == day(20), "hrv_last_night_avg"] = 1
    a, _, _ = build(well)
    b, _, _ = build(changed)
    a, b = metric(a, "hrv_last_night_avg"), metric(b, "hrv_last_night_avg")
    assert a.loc[day(20), "baseline_median"] == b.loc[day(20), "baseline_median"]
    assert a.loc[day(20), "baseline_spread"] == b.loc[day(20), "baseline_spread"]


def test_changing_later_data_leaves_earlier_days_unchanged():
    well = wellness(40)
    changed = well.copy()
    for column in ("hrv_last_night_avg", "rhr_bpm", "sleep_s", "stress_avg", "body_battery_max"):
        changed.loc[changed["calendar_date"] > day(25), column] = 1
    a, a_daily, _ = build(well)
    b, b_daily, _ = build(changed)
    cut = day(25)
    pd.testing.assert_frame_equal(
        a[a["date"] <= cut].reset_index(drop=True), b[b["date"] <= cut].reset_index(drop=True)
    )
    pd.testing.assert_frame_equal(
        a_daily[a_daily["date"] <= cut].reset_index(drop=True),
        b_daily[b_daily["date"] <= cut].reset_index(drop=True),
    )


def test_real_default_window_is_42_days():
    baseline, _, _ = build(wellness(60), config=RecoveryConfig())
    rows = metric(baseline, "hrv_last_night_avg")
    assert pd.isna(rows.loc[day(20), "score"])
    assert pd.notna(rows.loc[day(21), "score"])
    assert rows.loc[day(59), "baseline_n"] == 42


# --- device era -------------------------------------------------------------------------


def test_era_is_the_newest_file_on_or_before_the_date():
    dates = pd.date_range("2025-07-05", periods=5, freq="D")
    eras = era_by_date(
        dates, fit_table(("2025-07-06", "instinct_esports"), ("2025-07-08", "fenix7_pro_solar"))
    )
    assert list(eras) == ["instinct", "instinct", "instinct", "fenix", "fenix"]


def test_no_baseline_crosses_a_device_switch():
    files = fit_table(("2026-01-01", "instinct_esports"), ("2026-01-15", "fenix7_pro_solar"))
    baseline, _, issues = build(wellness(30), files=files)
    rows = metric(baseline, "hrv_last_night_avg")
    assert rows.loc[day(13), "device_era"] == "instinct"
    assert rows.loc[day(14), "device_era"] == "fenix"
    assert rows.loc[day(14), "baseline_n"] == 0
    assert pd.isna(rows.loc[day(18), "score"])  # 4 Fenix values so far
    assert rows.loc[day(19), "baseline_n"] == 5 and pd.notna(rows.loc[day(19), "score"])
    assert pd.isna(rows.loc[day(14), "trend_score"])
    assert [(i["check"], i["key"]) for i in issues] == [("device_switch", "2026-01-15")]


def test_a_changed_value_before_the_switch_does_not_reach_after_it():
    files = fit_table(("2026-01-01", "instinct_esports"), ("2026-01-15", "fenix7_pro_solar"))
    well = wellness(40)
    changed = well.copy()
    changed.loc[changed["calendar_date"] < day(14), "hrv_last_night_avg"] = 1
    a, _, _ = build(well, files=files)
    b, _, _ = build(changed, files=files)
    a, b = metric(a, "hrv_last_night_avg"), metric(b, "hrv_last_night_avg")
    pd.testing.assert_frame_equal(a.loc[day(14) :], b.loc[day(14) :])


def test_no_fit_files_means_one_unnamed_era():
    baseline, _, issues = build(wellness(12))
    rows = metric(baseline, "hrv_last_night_avg")
    assert rows["device_era"].isna().all() and pd.notna(rows.loc[day(11), "score"])
    assert issues == []


# --- levels and families ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("last", "level"),
    [(60.0, "none"), (56.0, "none"), (55.0, "notable"), (54.0, "large"), (50.0, "large")],
)
def test_metric_levels_at_their_boundaries(last, level):
    baseline, _, _ = build(wellness(11, hrv_last_night_avg=[60.0] * 10 + [last]))  # spread 3
    assert metric(baseline, "hrv_last_night_avg").loc[day(10), "level"] == level


@pytest.mark.parametrize(
    ("hrv", "rhr", "expected"),
    [
        (60.0, 55.0, "none"),
        (50.0, 55.0, "notable"),
        (60.0, 60.0, "notable"),
        (50.0, 60.0, "strong"),
        (None, 60.0, "notable"),
        (50.0, None, "notable"),
        (None, 55.0, "none"),
        (None, None, None),
    ],
)
def test_autonomic_family(hrv, rhr, expected):
    well = wellness(11, hrv_last_night_avg=[60.0] * 10 + [hrv], rhr_bpm=[55.0] * 10 + [rhr])
    _, daily, _ = build(well)
    value = daily.set_index("date").loc[day(10), "autonomic_level"]
    assert (pd.isna(value) and expected is None) or value == expected


def test_body_battery_has_a_score_and_never_a_level():
    baseline, daily, _ = build(wellness(11, body_battery_max=[80.0] * 10 + [20.0]))
    rows = metric(baseline, "body_battery_max")
    assert rows.loc[day(10), "score"] > 2
    assert rows["level"].isna().all() and rows["sustained"].isna().all()
    assert "body_battery_level" not in daily


def test_sustained_trend_uses_the_baseline_from_before_the_week():
    hrv = [60.0] * 10 + [50.0] * 7
    baseline, _, _ = build(wellness(17, hrv_last_night_avg=hrv))
    rows = metric(baseline, "hrv_last_night_avg")
    assert rows.loc[day(16), "trend_7d"] == 50
    # Baseline before the week (days 0–9): median 60, minimum spread 3.
    assert rows.loc[day(16), "trend_score"] == pytest.approx(10 / 3)
    assert bool(rows.loc[day(16), "sustained"]) is True


def test_trend_needs_five_of_seven_values():
    hrv = [60.0] * 10 + [50.0, 50, 50, 50, None, None, None]
    baseline, _, _ = build(wellness(17, hrv_last_night_avg=hrv))
    rows = metric(baseline, "hrv_last_night_avg")
    assert pd.isna(rows.loc[day(16), "trend_7d"])
    assert pd.isna(rows.loc[day(16), "sustained"])


# --- missing stays missing, availability ------------------------------------------------


def test_null_metric_gives_null_score_and_level_never_none():
    baseline, daily, _ = build(wellness(11, sleep_s=[25000.0] * 10 + [None]))
    row = metric(baseline, "sleep_s").loc[day(10)]
    assert pd.isna(row["score"]) and pd.isna(row["level"])
    assert pd.isna(daily.set_index("date").loc[day(10), "sleep_level"])


def test_known_by_labels():
    baseline, _, _ = build(wellness(3))
    known = baseline.groupby("metric")["known_by"].first().to_dict()
    assert known == {
        "body_battery_max": "end_of_day",
        "hrv_last_night_avg": "morning",
        "rhr_bpm": "end_of_day",
        "sleep_s": "morning",
        "stress_avg": "end_of_day",
    }


def test_partial_day_rule():
    dates = pd.date_range("2026-03-01", periods=3, freq="D")
    fetched = pd.Series(
        [pd.Timestamp("2026-03-02 00:00"), pd.Timestamp("2026-03-02 12:00")],
        index=dates[:2],
    )
    assert list(partial_dates(dates, fetched)) == [False, True, False]
    assert not partial_dates(dates, None).any()


def test_partial_day_withholds_whole_day_metrics_only():
    well = wellness(12)
    fetched = pd.Series(
        [pd.Timestamp(day(11)) + pd.Timedelta(hours=9)], index=[day(11)], dtype="datetime64[us]"
    )
    baseline, daily, issues = build(well, fetched=fetched)
    for name in ("rhr_bpm", "stress_avg", "body_battery_max"):
        row = metric(baseline, name).loc[day(11)]
        assert bool(row["partial"]) and pd.isna(row["score"]) and pd.notna(row["value"])
    for name in ("hrv_last_night_avg", "sleep_s"):
        row = metric(baseline, name).loc[day(11)]
        assert not bool(row["partial"]) and pd.notna(row["score"])
    assert pd.isna(daily.set_index("date").loc[day(11), "stress_level"])
    assert "partial_day" in [i["check"] for i in issues]


def test_partial_value_stays_out_of_later_baselines():
    well = wellness(12, rhr_bpm=[55.0] * 5 + [200.0] + [55.0] * 6)
    fetched = pd.Series([pd.Timestamp(day(5))], index=[day(5)], dtype="datetime64[us]")
    baseline, _, _ = build(well, fetched=fetched)
    assert metric(baseline, "rhr_bpm").loc[day(11), "baseline_n"] == 9


# --- subjective family (D43) ------------------------------------------------------------


@pytest.mark.parametrize(
    ("entry", "reasons"),
    [
        ({}, None),
        ({"recovery": 3}, "recovery 3"),
        ({"recovery": 4}, None),
        ({"sleep_quality": 2}, "sleep_quality 2"),
        ({"fatigue": 4}, "fatigue 4"),
        ({"soreness": 4}, "soreness 4"),
        ({"stress": 4}, "stress 4"),
        ({"illness": "above_neck"}, "illness"),
        ({"sleep_quality": 2, "fatigue": 4, "stress": 4}, "sleep_quality 2, fatigue 4, stress 4"),
    ],
)
def test_subjective_cut_offs(entry, reasons):
    morning = morning_table([{"entry_date": "2026-01-02", **entry}])
    _, daily, _ = build(wellness(3), morning=morning)
    row = daily.set_index("date").loc[day(1)]
    assert row["subjective_level"] == ("notable" if reasons else "none")
    assert (pd.isna(row["subjective_reasons"]) and reasons is None) or (
        row["subjective_reasons"] == reasons
    )


def test_no_entry_is_null_not_none():
    morning = morning_table([{"entry_date": "2026-01-02"}])
    _, daily, _ = build(wellness(3), morning=morning)
    assert pd.isna(daily.set_index("date").loc[day(0), "subjective_level"])


def test_journal_difference_from_usual_needs_14_entries():
    rows = [{"entry_date": day(i), "fatigue": 2} for i in range(14)]
    rows.append({"entry_date": day(14), "fatigue": 4})
    _, daily, _ = build(wellness(15), morning=morning_table(rows))
    table = daily.set_index("date")
    assert pd.isna(table.loc[day(13), "journal_fatigue_vs_usual"])
    assert table.loc[day(14), "journal_fatigue_vs_usual"] == 2


def test_journal_only_without_wellness_works():
    morning = morning_table([{"entry_date": "2026-01-02", "fatigue": 5}])
    baseline, daily, _ = build(wellness(0), morning=morning)
    assert daily.loc[0, "subjective_level"] == "notable"
    assert baseline["score"].isna().all()


# --- context ----------------------------------------------------------------------------


def load_table(trimp: list[float | None], ratio: list[float | None] | None = None) -> pd.DataFrame:
    dates = pd.date_range(START, periods=len(trimp), freq="D")
    rows = {"date": dates, "total_trimp": trimp}
    rows["trimp_7_28_ratio"] = ratio if ratio is not None else [None] * len(trimp)
    return pd.DataFrame(rows).reindex(columns=list(DAILY_COLUMNS)).astype(DAILY_COLUMNS)


def test_hard_day_before_uses_only_earlier_days():
    trimp = [float(i % 10) for i in range(40)] + [100.0, 0.0, 0.0]
    _, daily, _ = build(wellness(43), load=load_table(trimp))
    table = daily.set_index("date")
    assert bool(table.loc[day(41), "hard_day_before"]) is True  # D−1 was 100
    assert bool(table.loc[day(42), "hard_day_before"]) is False
    assert pd.isna(table.loc[day(29), "hard_day_before"])  # fewer than 30 earlier days


def test_hard_day_null_when_the_day_before_is_unknown():
    trimp = [5.0] * 40 + [None, 5.0]
    _, daily, _ = build(wellness(42), load=load_table(trimp))
    assert pd.isna(daily.set_index("date").loc[day(41), "hard_day_before"])


def test_load_rising_uses_the_day_before():
    ratio = [1.0, 1.4, 1.0, None, 1.0]
    _, daily, _ = build(wellness(5), load=load_table([1.0] * 5, ratio))
    table = daily.set_index("date")
    assert bool(table.loc[day(2), "load_rising"]) is True
    assert bool(table.loc[day(1), "load_rising"]) is False
    assert pd.isna(table.loc[day(4), "load_rising"])


def test_short_sleep_and_weekend_night():
    _, daily, _ = build(wellness(11, sleep_s=[25000.0] * 10 + [15000.0]))
    table = daily.set_index("date")
    assert bool(table.loc[day(10), "short_sleep"]) is True
    assert pd.isna(table.loc[day(0), "short_sleep"])
    saturday = day(2)  # 2026-01-03
    assert saturday.day_name() == "Saturday" and bool(table.loc[saturday, "weekend_night"]) is True
    assert bool(table.loc[day(4), "weekend_night"]) is False


def test_illness_and_injury_context_null_when_unknown():
    flags = pd.DataFrame(
        {
            "date": [day(1), day(2)],
            "injury_running": ["none", "niggle"],
            "injury_strength": ["prevents", "none"],
            "illness": ["above_neck", "none"],
            "flag_source": ["journal", "journal"],
        }
    ).astype(FLAG_COLUMNS)
    _, daily, _ = build(wellness(4), flags=flags)
    table = daily.set_index("date")
    assert bool(table.loc[day(1), "illness"]) is True and bool(table.loc[day(1), "injury"]) is True
    assert (
        bool(table.loc[day(2), "illness"]) is False and bool(table.loc[day(2), "injury"]) is False
    )
    assert pd.isna(table.loc[day(3), "illness"]) and pd.isna(table.loc[day(3), "injury"])


# --- report -----------------------------------------------------------------------------

CAUSAL = re.compile(
    r"\b(because|cause[ds]?|due to|led to|leads to|result(ed)? (of|in)|explain\w*|reason|"
    r"overtrain\w*|depress\w*|anxi\w*|diagnos\w*)\b",
    re.IGNORECASE,
)


def flagged_history():
    days = 80
    hrv = [60.0 + (i % 5) for i in range(days)]
    sleep = [25000.0 + 100 * (i % 5) for i in range(days)]
    for i in range(14, days, 5):
        hrv[i] = 30.0
    for i in range(14, days, 10):
        sleep[i] = 12000.0
    well = wellness(
        days, hrv_last_night_avg=hrv, sleep_s=sleep, rhr_bpm=[55.0] * (days - 1) + [70.0]
    )
    morning = morning_table([{"entry_date": day(days - 1), "fatigue": 5}])
    return build(well, morning=morning)


def test_report_has_no_causal_wording_and_shows_both_rates():
    baseline, daily, _ = flagged_history()
    text = render_recovery(baseline, daily, days=80)
    assert FOOTER in text
    assert CAUSAL.search(text.replace(FOOTER, "")) is None
    assert "on low-HRV days" in text and "on other days" in text
    assert "short sleep" in text
    assert "Check-in: fatigue 5" in text
    assert "HRV and resting HR together" in text


def test_footer_says_it_cannot_tell_the_kind_of_tiredness():
    assert "physical or mental" in FOOTER and "not medical advice" in FOOTER


def test_report_limits_days_and_handles_gaps():
    baseline, daily, _ = build(wellness(11, sleep_s=[25000.0] * 10 + [None]))
    text = render_recovery(baseline, daily, days=2)
    assert "2026-01-11" in text and "2026-01-09" not in text
    assert "no data" in text


def test_report_too_few_days_for_rates():
    well = wellness(11, hrv_last_night_avg=[60.0] * 10 + [30.0])
    baseline, daily, _ = build(well)
    daily.loc[daily["date"] == day(10), "hard_day_before"] = True
    text = render_recovery(baseline, daily, days=1)
    assert "too few low-HRV days" in text


def test_report_shows_injury_and_illness_without_rates():
    baseline, daily, _ = flagged_history()
    daily["injury"] = True  # a long period: a rate here would read 100% / 100%
    daily.loc[daily["date"] == day(79), "illness"] = True
    text = render_recovery(baseline, daily, days=1)
    assert "on low-HRV days" in text  # weekend night keeps its rates
    assert "    Also present: illness logged, injury logged" in text
    assert all("%" not in line for line in text.splitlines() if "logged" in line)


def test_report_injury_alone_has_no_rate_table():
    baseline, daily, _ = flagged_history()
    daily["injury"] = True
    rated = ["hard_day_before", "load_rising", "short_sleep", "weekend_night"]
    daily.loc[daily["date"] == day(79), rated] = False
    text = render_recovery(baseline, daily, days=1)
    assert "    Also present: injury logged" in text
    assert "on low-HRV days" not in text


def test_report_too_few_days_names_only_contexts_that_have_rates():
    well = wellness(11, hrv_last_night_avg=[60.0] * 10 + [30.0])
    baseline, daily, _ = build(well)
    last = daily["date"] == day(10)
    daily.loc[last, ["hard_day_before", "injury"]] = True
    text = render_recovery(baseline, daily, days=1)
    assert "hard day before, weekend night (too few low-HRV days" in text  # day(10) is a Sunday
    assert "    Also present: injury logged" in text
    assert "injury logged (too few" not in text


def test_report_without_data():
    assert "No recovery data" in render_recovery(
        empty(BASELINE_COLUMNS), empty(DAILY_RECOVERY_COLUMNS)
    )


def test_summary_lines():
    baseline, daily, _ = flagged_history()
    well = wellness(80)
    well["hrv_status"] = "BALANCED"
    text = "\n".join(recovery_summary(baseline, daily, well))
    assert "hrv_last_night_avg" in text and "family autonomic" in text and "BALANCED" in text
    assert "no data" in recovery_summary(None, None, well)[0]


# --- config -----------------------------------------------------------------------------


def test_recovery_config_defaults_and_overrides():
    assert recovery_config_from(None) == RecoveryConfig(42, 21, 1.5, 2.0, 1.0)
    assert (
        recovery_config_from({"baseline_days": 60, "baseline_min_values": 30}).baseline_days == 60
    )


@pytest.mark.parametrize(
    "values",
    [
        {"unknown": 1},
        {"baseline_min_values": 50},
        {"notable": 3.0},
        {"sustained": 0},
    ],
)
def test_recovery_config_rejects_bad_values(values):
    with pytest.raises(LoadConfigError):
        recovery_config_from(values)


def test_changing_the_window_changes_the_result():
    well = wellness(40)
    a, _, _ = build(well, config=RecoveryConfig(baseline_days=10, baseline_min_values=5))
    b, _, _ = build(well, config=RecoveryConfig(baseline_days=20, baseline_min_values=5))
    assert metric(a, "hrv_last_night_avg").loc[day(12), "baseline_n"] == 10
    assert metric(b, "hrv_last_night_avg").loc[day(12), "baseline_n"] == 12
