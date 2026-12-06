"""M8: the display calculations and the charts, on hand-computed synthetic tables."""

from __future__ import annotations

import json

import pandas as pd
import pytest

from coach.analysis import views
from coach.analysis.deviations import render_recovery
from coach.app import charts
from coach.config import Settings
from coach.features.config import RecoveryConfig
from coach.features.daily import build_daily_load
from coach.features.sessions import SESSION_COLUMNS
from coach.transform.macrofactor import MUSCLE_SET_COLUMNS, NUTRITION_COLUMNS
from tests.dashboard_data import typed, write_processed
from tests.test_features import wellness
from tests.test_nutrition_features import nutrition as make_nutrition
from tests.test_recovery import CAUSAL

TODAY = pd.Timestamp("2026-11-04")  # a Wednesday
MONDAY = pd.Timestamp("2026-03-09")
CONFIG = RecoveryConfig()


def session(
    date, group="run", kind="running", minutes=60.0, km=10.0, climb=100.0, trimp=50.0, **kw
):
    number = kw.pop("number", 0)
    return {
        "session_id": f"s{date}{kind}{number}",
        "date": pd.Timestamp(date),
        "sport_group": group,
        "activity_type": kind,
        "duration_s": minutes * 60.0,
        "distance_m": None if km is None else km * 1000.0,
        "elevation_gain_m": climb,
        "trimp": trimp,
        **kw,
    }


def strength(date, sets=None, tonnage=None, number=0, **parts):
    return session(
        date, "strength", "strength_training", 45.0, None, None, 30.0, number=number,
        mf_working_sets=sets, mf_tonnage_kg=tonnage, **parts,
    )  # fmt: skip


def tables(*rows, start="2026-03-02", days=23, skip=()) -> views.Tables:
    sessions = typed(list(rows), SESSION_COLUMNS)
    well = wellness(start, days, skip=skip)
    return views.Tables({"session_load": sessions, "daily_load": build_daily_load(sessions, well)})


def week_of(weekly: pd.DataFrame, start) -> pd.Series:
    return weekly[weekly["start"] == pd.Timestamp(start)].iloc[0]


NOW = pd.Timestamp("2026-03-24")  # a Tuesday


# --- weeks -----------------------------------------------------------------------------------


def test_a_week_runs_from_monday_to_sunday():
    weekly = views.weekly_summary(
        tables(
            session("2026-03-02", trimp=2.0),  # starts daily_load, so that week is observed
            session("2026-03-08", trimp=1.0),  # Sunday: the week before
            session("2026-03-09", trimp=10.0),  # Monday
            session("2026-03-15", trimp=100.0),  # Sunday
            session("2026-03-16", trimp=1000.0),  # Monday: the week after
        ),
        NOW,
    )
    assert week_of(weekly, "2026-03-02")["load"] == 3
    assert week_of(weekly, MONDAY)["load"] == 110
    assert week_of(weekly, "2026-03-16")["load"] == 1000
    assert week_of(weekly, MONDAY)["end"] == pd.Timestamp("2026-03-16")


def test_six_observed_days_make_a_week_and_five_do_not():
    five = ["2026-03-09", "2026-03-10"]
    six = ["2026-03-16"]
    weekly = views.weekly_summary(
        tables(
            session("2026-03-03"),
            session("2026-03-11"),
            session("2026-03-18"),
            skip=[*five, *six],
        ),
        NOW,
    )
    below = week_of(weekly, MONDAY)
    assert below["observed_days"] == 5 and below["status"] == "no_data"
    for column in ("load", "distance_km", "time_ran_h", "sets", "time_in_zone_1_s"):
        assert pd.isna(below[column]), f"{column} is unknown, not 0"
    above = week_of(weekly, "2026-03-16")
    assert above["observed_days"] == 6 and above["status"] == "full" and above["load"] == 50


def test_a_week_with_no_observed_day_keeps_its_row():
    sessions = [session("2026-03-02"), session("2026-03-23")]
    # Wellness only in the first and last week: two whole weeks in between hold nothing.
    well = pd.concat([wellness("2026-03-02", 7), wellness("2026-03-23", 2)], ignore_index=True)
    frame = typed(sessions, SESSION_COLUMNS)
    both = views.Tables({"session_load": frame, "daily_load": build_daily_load(frame, well)})
    weekly = views.weekly_summary(both, NOW)
    assert list(weekly["status"]) == ["full", "no_data", "no_data", "so_far"]
    assert weekly["start"].tolist() == list(pd.date_range("2026-03-02", periods=4, freq="7D"))


def test_the_week_still_running_is_so_far_and_waits_for_the_coverage_rule():
    weekly = views.weekly_summary(tables(session("2026-03-23", trimp=7.0)), NOW)
    current = weekly.iloc[-1]
    assert current["start"] == pd.Timestamp("2026-03-23") and current["status"] == "so_far"
    assert current["so_far"] and current["observed_days"] == 2 and current["load"] == 7


def test_a_real_zero_stays_zero():
    weekly = views.weekly_summary(tables(session("2026-03-03")), NOW)
    empty = week_of(weekly, MONDAY)
    assert empty["status"] == "full"
    for column in ("load", "distance_km", "time_ran_h", "time_on_feet_h", "sets", "tonnage_kg"):
        assert empty[column] == 0, column


def test_known_sets_are_shown_beside_the_count_without_data():
    weekly = views.weekly_summary(
        tables(
            strength("2026-03-09", sets=8.0, tonnage=1000.0),
            strength("2026-03-10", sets=6.0, tonnage=500.0),
            strength("2026-03-11"),  # Garmin-only: no MacroFactor sets
            strength("2026-03-16"),  # a week with none known at all
        ),
        NOW,
    )
    week = week_of(weekly, MONDAY)
    assert week["sets"] == 14 and week["sessions_without_sets"] == 1
    assert week["tonnage_kg"] == 1500 and week["strength_sessions"] == 3
    unknown = week_of(weekly, "2026-03-16")
    assert pd.isna(unknown["sets"]) and pd.isna(unknown["tonnage_kg"])
    assert unknown["sessions_without_sets"] == 1
    assert views._sets_note({"sets": 14.0, "without": 1}) == "+ 1 session without set data"
    assert views._sets_note({"sets": 0.0, "without": 2}) == "2 sessions without set data"
    assert views._sets_note({"sets": 14.0, "without": 0}) is None


def test_tonnage_parts_add_up_per_week():
    parts = {
        "mf_tonnage_lower_kg": 600.0,
        "mf_tonnage_upper_kg": 300.0,
        "mf_tonnage_other_kg": 50.0,
        "mf_tonnage_unmapped_kg": 50.0,
    }
    weekly = views.weekly_summary(
        tables(
            strength("2026-03-09", sets=5.0, tonnage=1000.0, **parts),
            strength("2026-03-12", sets=5.0, tonnage=1000.0, **parts),
        ),
        NOW,
    )
    week = week_of(weekly, MONDAY)
    assert week["tonnage_kg"] == 2000
    assert sum(week[column] for column in views.TONNAGE_PARTS.values()) == 2000
    assert week["mf_tonnage_lower_kg"] == 1200
    long = views.tonnage_long(weekly)
    assert long[long["start"] == MONDAY]["kg"].sum() == 2000


def test_without_a_list_the_weekly_split_stays_unknown():
    weekly = views.weekly_summary(tables(strength("2026-03-09", sets=5.0, tonnage=1000.0)), NOW)
    assert weekly["mf_tonnage_lower_kg"].isna().all()
    assert week_of(weekly, MONDAY)["tonnage_kg"] == 1000
    assert views.tonnage_long(weekly).empty


def test_time_ran_and_time_on_feet():
    weekly = views.weekly_summary(
        tables(
            session("2026-03-09", minutes=60.0),  # a road run
            session("2026-03-10", kind="treadmill_running", minutes=30.0, climb=None),
            session("2026-03-11", "trail_run", "trail_running", minutes=30.0),
            session("2026-03-12", "walk_hike", "hiking", minutes=120.0),
            session("2026-03-13", "walk_hike", "walking", minutes=60.0),
            session("2026-03-14", "ride", "cycling", minutes=600.0),
        ),
        NOW,
    )
    week = week_of(weekly, MONDAY)
    assert week["time_ran_h"] == 2, "road, treadmill and trail all count as running"
    assert week["hiking_h"] == 2 and week["walking_h"] == 1
    assert week["time_on_feet_h"] == 5, "a hike counts in time on feet only; a ride in neither"
    assert week["treadmill_runs"] == 1
    feet = views.time_on_feet_long(weekly)
    assert feet[feet["start"] == MONDAY].set_index("kind")["hours"].to_dict() == {
        "Running": 2,
        "Hiking": 2,
        "Walking": 1,
    }


def test_longest_run_and_zones_are_for_running_only():
    weekly = views.weekly_summary(
        tables(
            session("2026-03-09", minutes=40.0, time_in_zone_1_s=600.0, time_in_zone_2_s=1800.0),
            session("2026-03-10", minutes=70.0, time_in_zone_2_s=4200.0),
            session("2026-03-11", "ride", "cycling", minutes=300.0, time_in_zone_1_s=18000.0),
        ),
        NOW,
    )
    week = week_of(weekly, MONDAY)
    assert week["longest_min"] == 70
    assert week["time_in_zone_1_s"] == 10 and week["time_in_zone_2_s"] == 100
    zones = views.zones_long(weekly)
    assert set(zones[zones["start"] == MONDAY]["zone"]) == {"z1 < 60 %", "z2 60-70 %"}


def test_the_chart_folds_8_groups_to_6_and_the_table_keeps_all_8():
    weekly = views.weekly_summary(
        tables(
            session("2026-03-09", "run", "running", trimp=10.0),
            session("2026-03-10", "trail_run", "trail_running", trimp=20.0),
            session("2026-03-11", "other", "yoga", km=None, climb=None, trimp=5.0),
            session("2026-03-12", "climb", "bouldering", km=None, climb=None, trimp=4.0),
        ),
        NOW,
    )
    long = views.weekly_load_long(weekly)
    week = long[long["start"] == MONDAY].set_index("group")["trimp"]
    assert week["Running"] == 30 and week["Other"] == 9 and week["Strength"] == 0
    assert set(long["group"]) == set(views.FOLDED_GROUPS)
    table = views.weekly_load_table(weekly)
    row = table[table["Week of"] == MONDAY.date()].iloc[0]
    assert (
        row["Run"] == 10 and row["Trail run"] == 20 and row["Other"] == 5 and row["Climbing"] == 4
    )


def test_ranges():
    weekly = views.weekly_summary(tables(session("2026-03-09")), NOW)
    assert len(views.weeks_in_range(weekly, "All", None)) == len(weekly)
    assert len(views.weeks_in_range(weekly, "12 weeks", None)) == len(weekly)  # only 4 exist
    picked = views.weeks_in_range(weekly, "This watch", pd.Timestamp("2026-03-18"))
    assert picked["start"].iloc[0] == pd.Timestamp("2026-03-16"), "the week holding the switch"
    many = views.weeks_in_range(pd.concat([weekly] * 10, ignore_index=True), "26 weeks", None)
    assert len(many) == 26


def test_the_current_watch_and_device_switches():
    dates = pd.date_range("2026-03-01", periods=6, freq="D")
    eras = ["instinct", "instinct", None, "fenix", "fenix", "fenix"]
    daily = pd.DataFrame({"date": dates, "device_era": pd.array(eras, dtype="string")})
    data = views.Tables({"daily_recovery": daily})
    assert views.current_watch_start(data) == pd.Timestamp("2026-03-04")
    assert views.device_switches(data, dates[0], dates[-1]) == [pd.Timestamp("2026-03-04")]
    assert views.device_switches(data, dates[4], dates[-1]) == [], "outside the range"

    one_watch = daily.assign(device_era=pd.array(["fenix"] * 6, dtype="string"))
    data = views.Tables({"daily_recovery": one_watch})
    assert views.current_watch_start(data) == dates[0]
    assert views.device_switches(data, dates[0], dates[-1]) == []

    assert views.current_watch_start(views.Tables()) is None
    no_era = daily.assign(device_era=pd.array([None] * 6, dtype="string"))
    assert views.current_watch_start(views.Tables({"daily_recovery": no_era})) is None


def test_logged_injury_and_illness_become_spans_and_nothing_logged_gives_none():
    rows = []
    for day, running, illness in (
        ("2026-03-01", "limits", None),
        ("2026-03-02", "limits", None),
        ("2026-03-03", None, None),  # not logged: a break in the span
        ("2026-03-04", "prevents", "none"),
        ("2026-03-05", "niggle", "above_neck"),
        ("2026-03-06", "none", "none"),
    ):
        rows.append(
            {
                "date": pd.Timestamp(day),
                "injury_running": running,
                "injury_strength": None,
                "illness": illness,
            }
        )
    flags = pd.DataFrame(rows).astype({"date": "datetime64[us]"})
    spans = views.flag_spans(
        views.Tables({"daily_flags": flags}), pd.Timestamp("2026-03-02"), pd.Timestamp("2026-03-31")
    )
    assert spans["note"].tolist() == [
        "injury: limits running",
        "injury: prevents running",
        "illness: above the neck",
    ]
    assert spans["start"].iloc[0] == pd.Timestamp("2026-03-02"), "clipped to the range"
    assert spans["end"].iloc[0] == pd.Timestamp("2026-03-03"), "the end is exclusive"
    assert views.flag_spans(views.Tables(), MONDAY, NOW).empty


# --- nutrition (D49, D51) --------------------------------------------------------------------


def nutrition_table(*rows) -> pd.DataFrame:
    """(kcal, status[, expenditure]) per day from 2026-03-02, a Monday."""
    out = []
    for i, row in enumerate(rows):
        kcal, status = row[0], row[1]
        out.append(
            {
                "date": pd.Timestamp("2026-03-02") + pd.Timedelta(days=i),
                "calories_kcal": kcal,
                "protein_g": None if kcal is None else 100.0,
                "carbs_g": None if kcal is None else 200.0,
                "fat_g": None if kcal is None else 50.0,
                "log_status": status,
                "macros_logged": None if kcal is None else True,
                "macros_complete": None if kcal is None else i % 2 == 0,
                "expenditure_kcal": row[2] if len(row) > 2 else 3000.0,
            }
        )
    return typed(out, NUTRITION_COLUMNS)


GOOD = (2000.0, "complete")
SKIP = (None, "missing")


def test_calories_use_complete_and_fasting_days_only():
    table = nutrition_table(
        GOOD,
        (0.0, "fasting"),  # a real 0: counts
        (9000.0, "partial"),  # left out
        SKIP,  # left out
        GOOD,
        GOOD,
        GOOD,
    )
    # 5 usable days: (2000 + 0 + 2000 + 2000 + 2000) / 5 = 1600.
    assert views.calorie_trends(table)["7-day average"].iloc[6] == 1600


def test_seven_day_calories_need_five_days_and_twenty_eight_need_twenty():
    four = nutrition_table(GOOD, GOOD, SKIP, SKIP, GOOD, SKIP, GOOD)
    five = nutrition_table(GOOD, GOOD, SKIP, GOOD, GOOD, SKIP, GOOD)
    assert pd.isna(views.calorie_trends(four)["7-day average"].iloc[6])
    assert views.calorie_trends(five)["7-day average"].iloc[6] == 2000
    nineteen = nutrition_table(*([GOOD] * 19))
    twenty = nutrition_table(*([GOOD] * 20))
    assert views.calorie_trends(nineteen)["28-day average"].isna().all()
    assert views.calorie_trends(twenty)["28-day average"].iloc[-1] == 2000


def test_trailing_means_never_look_ahead():
    base = [GOOD] * 40
    changed = [*base[:30], (9000.0, "complete"), *base[31:]]
    before = views.calorie_trends(nutrition_table(*base))
    after = views.calorie_trends(nutrition_table(*changed))
    columns = ["7-day average", "28-day average"]
    pd.testing.assert_frame_equal(before[columns].iloc[:30], after[columns].iloc[:30])
    assert after["7-day average"].iloc[30] != before["7-day average"].iloc[30]


def test_lines_stop_at_the_last_logged_day_and_keep_one_row_per_date():
    table = nutrition_table(GOOD, SKIP, GOOD)
    trends = views.calorie_trends(table)
    assert len(trends) == 3
    assert trends["date"].max() == pd.Timestamp("2026-03-04")


def test_macros_are_labelled_at_least_with_the_share_of_complete_days():
    days = [GOOD] * 20
    macros = views.macro_trends(nutrition_table(*days))
    last = macros.iloc[-1]
    assert last["Protein"] == 100 and last["Carbs"] == 200 and last["Fat"] == 50
    assert last["complete_share"] == 0.5, "every other day is complete in this table"
    assert macros["Protein"].iloc[:19].isna().all(), "28-day mean needs 20 days"


def test_macros_leave_out_days_with_calories_only():
    rows = [GOOD] * 21
    table = nutrition_table(*rows)
    table.loc[0, ["protein_g", "carbs_g", "fat_g"]] = None
    table.loc[0, "macros_logged"] = False
    assert views.macro_trends(table)["Protein"].iloc[-1] == 100
    table.loc[1:3, "protein_g"] = 0.0  # logged zero is a real value, unlike the row above
    assert views.macro_trends(table)["Protein"].iloc[-1] == pytest.approx(85)


def test_a_week_needs_five_usable_days_for_its_bar():
    table = nutrition_table(
        # Week 1: 5 usable days at 500 under the estimate; partial and missing left out.
        (2500.0, "complete"),
        (2500.0, "complete"),
        (2500.0, "complete"),
        (2500.0, "complete"),
        (2500.0, "complete"),
        (9000.0, "partial"),
        SKIP,
        # Week 2: 4 usable days: no bar.
        (3500.0, "complete"),
        (3500.0, "complete"),
        (3500.0, "complete"),
        (3500.0, "complete"),
        SKIP,
        SKIP,
        SKIP,
        # Week 3: a fasting day counts; one day without an estimate does not.
        (0.0, "fasting"),
        (3600.0, "complete"),
        (3600.0, "complete"),
        (3600.0, "complete"),
        (3600.0, "complete"),
        (3600.0, "complete", None),
    )
    balance = views.energy_balance_weeks(table)
    assert balance["days"].tolist() == [5, 4, 5]
    assert balance["average"].iloc[0] == -500 and balance["side"].iloc[0] == "Below the estimate"
    assert pd.isna(balance["average"].iloc[1]) and pd.isna(balance["side"].iloc[1])
    assert balance["average"].iloc[2] == pytest.approx((-3000 + 4 * 600) / 5)
    logged = views.days_logged_weeks(table)
    assert logged["days"].tolist() == [5, 4, 6]


def test_estimates_past_the_last_logged_day_are_never_compared():
    table = nutrition_table(*([GOOD] * 5))
    balance = views.energy_balance_weeks(table)
    assert balance["start"].max() == pd.Timestamp("2026-03-02")
    assert balance["days"].iloc[0] == 5


# --- food and recovery, week by week (M10, D71) ---------------------------------------------


def food_recovery_tables(alcohol: bool = True) -> views.Tables:
    """Three weeks from Mon 2 Mar 2026. Food: 7 usable days with alcohol on 2, then 4 usable
    days, then 5 without alcohol. HRV: 7 values, then 4. Resting HR in week 1: 5 values, one of
    them on a day not finished. Check-ins: 5 in week 3. Week 4 is still running."""
    food = [{"alcohol_g": 20.0}, {"alcohol_g": 35.0}, *[{}] * 5]
    food += [*[{}] * 4, *[{"log_status": "missing"}] * 3]
    food += [*[{}] * 5, *[{"log_status": "missing"}] * 2]
    nutrition = make_nutrition(*food)
    if not alcohol:
        nutrition = nutrition.drop(columns="alcohol_g")
    rows = []
    for n in range(7):
        rows.append(("hrv_last_night_avg", n, 60.0 + n, False))
    for n in range(7, 11):
        rows.append(("hrv_last_night_avg", n, 50.0, False))
    for n in range(5):
        rows.append(("rhr_bpm", n, 50.0 + n, n == 4))
    baseline = pd.DataFrame(
        [
            {
                "date": MONDAY_FOOD + pd.Timedelta(days=n),
                "metric": metric,
                "value": value,
                "partial": partial,
                "score": 0.0,
                "device_era": "fenix",
            }
            for metric, n, value, partial in rows
        ]
    )
    morning = pd.DataFrame(
        {
            "entry_date": [MONDAY_FOOD + pd.Timedelta(days=14 + n) for n in range(5)],
            "recovery": [5.0, 6.0, 7.0, 6.0, 8.0],
        }
    )
    return views.Tables(
        {"daily_nutrition": nutrition, "recovery_baseline": baseline, "journal_morning": morning}
    )


MONDAY_FOOD = pd.Timestamp("2026-03-02")
FOOD_TODAY = pd.Timestamp("2026-03-25")  # Wednesday of week 4


def test_food_and_recovery_weeks_need_5_values_and_stop_at_the_last_finished_week():
    frame = views.food_recovery_weeks(food_recovery_tables(), FOOD_TODAY)
    assert list(frame["start"]) == [MONDAY_FOOD + pd.Timedelta(weeks=w) for w in range(3)]
    assert (frame["end"] - frame["start"] == pd.Timedelta(days=7)).all()
    assert frame["intake_vs_estimate"].tolist()[0] == -500  # 2,000 against 2,500
    assert (
        pd.isna(frame["intake_vs_estimate"].iloc[1]) and frame["intake_vs_estimate"].iloc[2] == -500
    )
    assert frame["alcohol_days"].iloc[0] == 2 and pd.isna(frame["alcohol_days"].iloc[1])
    assert frame["alcohol_days"].iloc[2] == 0, "5 usable days without alcohol: a real 0"
    assert frame["hrv"].iloc[0] == 63 and frame["hrv"].isna().iloc[1:].all()
    assert frame["rhr"].isna().all(), "a day not finished is left out: 4 values"
    assert frame["recovery"].iloc[:2].isna().all()
    assert frame["recovery"].iloc[2] == 6
    assert views.food_recovery_missing(frame, food_recovery_tables().get("daily_nutrition")) == [
        "resting HR"
    ]


def test_the_intake_panel_is_the_weekly_figure_of_the_bars_above():
    tables = food_recovery_tables()
    frame = views.food_recovery_weeks(tables, FOOD_TODAY)
    bars = views.energy_balance_weeks(tables.get("daily_nutrition")).set_index("start")["average"]
    pd.testing.assert_series_equal(
        frame.set_index("start")["intake_vs_estimate"],
        bars.reindex(frame["start"]),
        check_names=False,
    )


def test_food_and_recovery_without_a_food_log_or_with_an_old_table():
    tables = food_recovery_tables()
    del tables.frames["daily_nutrition"]
    assert views.food_recovery_weeks(tables, FOOD_TODAY) is None
    old = food_recovery_tables(alcohol=False)
    frame = views.food_recovery_weeks(old, FOOD_TODAY)
    assert frame["alcohol_days"].isna().all() and frame["intake_vs_estimate"].notna().any()
    missing = views.food_recovery_missing(frame, old.get("daily_nutrition"))
    assert "alcohol (run `coach rebuild`)" in missing


def test_the_food_and_recovery_chart_keeps_each_panel_on_one_axis_and_pairs_nothing():
    tables = food_recovery_tables()
    frame = views.food_recovery_weeks(tables, FOOD_TODAY)
    spec = charts.food_recovery_chart(frame, [MONDAY_FOOD + pd.Timedelta(days=3)]).to_dict()
    assert spec["resolve"]["scale"]["x"] == "shared" and len(spec["vconcat"]) == 5
    food, recovery = {"intake_vs_estimate", "alcohol_days"}, {"hrv", "rhr", "recovery"}
    text = json.dumps(spec)
    assert "regression" not in text and "loess" not in text, "no fitted lines"
    switch_panels = []
    for panel in spec["vconcat"]:
        assert panel["title"] and panel["height"] >= 100, "a title and a minimum height each"
        assert "resolve" not in panel, "no second y-axis"
        y_fields = set()
        for layer in panel["layer"]:
            encoding = layer.get("encoding", {})
            fields = {v.get("field") for v in encoding.values() if isinstance(v, dict)}
            assert not (fields & food and fields & recovery), "no mark pairs food with recovery"
            if "field" in encoding.get("y", {}):
                y_fields.add(encoding["y"]["field"])
            mark = layer["mark"]["type"]
            if mark == "rect":  # the week's hover target: all five values as text
                tips = encoding["tooltip"]
                assert len(tips) == 6, "the week and all five values"
                for row in spec["datasets"][layer["data"]["name"]]:
                    assert all(row[t["field"]] is not None for t in tips if t["type"] == "nominal")
            if mark == "rule":
                switch_panels.append(panel["title"])
    for part in _walk(spec):
        field = part.get("field")
        assert not isinstance(field, str) or ("'" not in field and "." not in field), field
        assert len(y_fields) == 1, (panel["title"], y_fields)
    assert switch_panels == [spec["vconcat"][3]["title"]], "the device switch on resting HR"
    titles = " ".join(panel["title"] for panel in spec["vconcat"])
    assert CAUSAL.search(titles) is None


def test_weight_mean_needs_three_weigh_ins_in_seven_days():
    weights = pd.DataFrame(
        {
            "date": pd.to_datetime(["2026-03-02", "2026-03-04", "2026-03-20", "2026-03-30"]),
            "weight_kg": [80.0, 81.0, 90.0, 91.0],
        }
    )
    trend = views.weight_trend(views.Tables({"daily_body_weight": weights}))
    assert trend["average"].isna().all(), "never 3 weigh-ins within 7 days"
    assert len(trend) == 29 and trend["weigh_in"].notna().sum() == 4
    weights = pd.DataFrame(
        {
            "date": pd.to_datetime(["2026-03-02", "2026-03-04", "2026-03-06"]),
            "weight_kg": [80.0, 81.0, 82.0],
        }
    )
    trend = views.weight_trend(views.Tables({"daily_body_weight": weights}))
    assert trend["average"].iloc[-1] == 81
    assert trend["average"].iloc[:-1].isna().all()


def test_sets_per_muscle_keep_fractions_and_tell_zero_from_no_workout():
    rows = [
        {"date": pd.Timestamp("2026-03-09"), "muscle": "Chest", "sets": 3.0},
        {"date": pd.Timestamp("2026-03-11"), "muscle": "Chest", "sets": 1.5},
        {"date": pd.Timestamp("2026-03-09"), "muscle": "Quads", "sets": 0.5},
        {"date": pd.Timestamp("2026-03-23"), "muscle": "Quads", "sets": 2.0},
    ]
    table, last = views.muscle_sets_table(
        views.Tables({"mf_muscle_sets": typed(rows, MUSCLE_SET_COLUMNS)})
    )
    assert last == pd.Timestamp("2026-03-23")
    assert list(table.columns)[-3:] == ["9 Mar", "16 Mar", "23 Mar"]
    assert len(table.columns) == 13, "the muscle and 12 weeks"
    assert table["Muscle"].tolist() == ["Quads", "Chest"], "lower body first"
    rows = table.set_index("Muscle")
    assert rows.loc["Chest", "9 Mar"] == 4.5 and rows.loc["Quads", "9 Mar"] == 0.5
    assert pd.isna(rows.loc["Chest", "16 Mar"]), "no workout that week: blank"
    assert rows.loc["Chest", "23 Mar"] == 0, "a workout without this muscle: a real 0"
    assert views.muscle_sets_table(views.Tables()) == (None, None)


# --- the made-up athlete: dates, Today, same numbers -----------------------------------------


@pytest.fixture(scope="module")
def athlete(tmp_path_factory) -> views.Tables:
    folder = tmp_path_factory.mktemp("athlete")
    settings = Settings(data_dir=folder / "data", db_dir=folder / "local")
    write_processed(settings, TODAY)
    return views.load_tables(settings.processed_dir)


@pytest.fixture(scope="module")
def stale(tmp_path_factory) -> views.Tables:
    folder = tmp_path_factory.mktemp("stale")
    settings = Settings(data_dir=folder / "data", db_dir=folder / "local")
    write_processed(settings, TODAY, data_ends_days_ago=3)
    return views.load_tables(settings.processed_dir)


def test_morning_shows_last_night_scored_and_todays_whole_day_values_unfinished(athlete):
    view = views.today_view(athlete, TODAY, CONFIG)
    night = view["night"]
    assert night["heading"] == "Last night, from the watch" and night["date"] == "2026-11-04"
    assert [m["metric"] for m in night["metrics"]] == ["hrv_last_night_avg", "sleep_s"]
    assert all(m["score"] is not None and not m["partial"] for m in night["metrics"])
    assert night["garmin_hrv_status"] == "BALANCED"

    whole_day = view["whole_day"]
    assert whole_day["heading"] == "Yesterday, whole day" and whole_day["date"] == "2026-11-03"
    assert [m["metric"] for m in whole_day["metrics"]] == ["rhr_bpm", "stress_avg"]
    assert all(m["score"] is not None for m in whole_day["metrics"])

    unfinished = {m["metric"]: m for m in view["unfinished"]}
    assert set(unfinished) == {"rhr_bpm", "stress_avg", "body_battery_max"}
    for metric in unfinished.values():
        assert metric["partial"] and metric["score"] is None and metric["value"] is not None
        assert metric["wording"] == "day not finished, no score yet"


def test_old_data_is_never_called_today_or_last_night(stale):
    view = views.today_view(stale, TODAY, CONFIG)
    night, whole_day, window = view["night"], view["whole_day"], view["window"]
    assert night["date"] == "2026-11-01" and night["age_days"] == 3
    assert night["heading"] == "The night before Sun 1 Nov (3 days ago), from the watch"
    assert whole_day["heading"] == "Sun 1 Nov, whole day (3 days ago)"
    assert view["unfinished"] == []
    assert window["stale"] and window["end"] == "2026-11-01"
    assert window["heading"].startswith("7 days up to Sun 1 Nov (3 days ago)")
    garmin = view["freshness"][0]
    assert garmin["age_days"] == 3 and garmin["text"] == "1 Nov (3 days ago)"
    assert garmin["command"] == "coach fetch"


def test_seven_day_figures_end_yesterday_and_todays_session_has_its_own_line(athlete):
    view = views.today_view(athlete, TODAY, CONFIG)
    window = view["window"]
    assert window["end"] == "2026-11-03" and not window["stale"]
    items = {item["key"]: item for item in window["items"]}
    daily = athlete.get("daily_load").set_index("date")
    end = daily.loc[pd.Timestamp("2026-11-03")]
    assert items["load"]["value"] == pytest.approx(end["total_trimp_7d"])
    assert items["load"]["average"] == pytest.approx(end["total_trimp_28d"] / 4)
    assert items["distance"]["value"] == pytest.approx(end["run_all_distance_m_7d"])
    assert items["climb"]["value"] == pytest.approx(end["run_all_elevation_gain_m_7d"])
    assert items["longest_run"]["value"] == pytest.approx(end["run_all_longest_s_7d"])
    assert [s["sport"] for s in view["today_sessions"]] == ["Run"]
    assert view["today_sessions"][0]["duration_text"] == "0h30"


def test_time_on_feet_in_the_window_is_time_ran_plus_walking_and_hiking():
    data = tables(
        session("2026-03-09", minutes=60.0),
        session("2026-03-10", "walk_hike", "hiking", minutes=90.0),
    )
    items = {i["key"]: i for i in views.last_7_days(data, pd.Timestamp("2026-03-15"))}
    assert items["time_ran"]["text"] == "1h00" and items["time_on_feet"]["text"] == "2h30"


def test_the_window_reports_treadmill_runs_and_sessions_without_sets():
    data = tables(
        session("2026-03-09", kind="treadmill_running", climb=None),
        strength("2026-03-10", sets=14.0, tonnage=2000.0),
        strength("2026-03-11"),
        session("2026-02-02"),
        start="2026-02-02",
        days=50,
    )
    items = {i["key"]: i for i in views.last_7_days(data, pd.Timestamp("2026-03-15"))}
    assert items["climb"]["note"] == "1 treadmill run without climb"
    assert items["sets"]["text"] == "14 sets"
    assert items["sets"]["note"] == "+ 1 session without set data"
    assert items["tonnage"]["text"] == "2.0 t"
    assert items["sets"]["compare"].startswith("28-day average at least"), "a lower bound"


def test_a_week_with_only_unknown_strength_sessions_is_not_zero_tonnes():
    data = tables(strength("2026-03-09"), strength("2026-03-11"))
    items = {i["key"]: i for i in views.last_7_days(data, pd.Timestamp("2026-03-15"))}
    for key in ("sets", "tonnage"):
        assert items[key]["value"] is None and items[key]["text"] == "no set data", key
    assert items["sets"]["note"] == "2 sessions without set data"


def test_a_week_with_no_strength_session_is_a_real_zero():
    data = tables(session("2026-03-09"))
    items = {i["key"]: i for i in views.last_7_days(data, pd.Timestamp("2026-03-15"))}
    assert items["sets"]["value"] == 0 and items["sets"]["text"] == "0 sets"
    assert items["tonnage"]["value"] == 0 and items["tonnage"]["text"] == "0.0 t"
    assert items["sets"]["note"] is None


def test_every_value_on_today_fits_a_tile(athlete):
    # A long value is cut off on screen ("2 sessions w..."), so longer text goes in the note.
    for item in views.today_view(athlete, TODAY, CONFIG)["window"]["items"]:
        assert len(item["text"]) <= 21, item["text"]


def test_too_few_observed_days_give_no_seven_day_figure():
    data = tables(session("2026-03-09"), skip=["2026-03-10", "2026-03-11"])
    items = {i["key"]: i for i in views.last_7_days(data, pd.Timestamp("2026-03-15"))}
    assert items["load"]["value"] is None and items["load"]["text"] == "not enough watch days"


def test_todays_view_is_plain_data_the_phone_can_publish(athlete):
    text = json.dumps(views.today_view(athlete, TODAY, CONFIG))
    assert "2026-11-04" in text


def test_a_flagged_metric_gets_the_same_rates_as_coach_recovery(athlete):
    baseline, daily = athlete.get("recovery_baseline"), athlete.get("daily_recovery")
    report = render_recovery(baseline, daily, days=7)
    found = views.flagged_context(athlete, TODAY)
    with_rates = [f for f in found if f["rates"] and not f["too_few_days"]]
    assert with_rates, "the made-up athlete has flagged days"
    for context in with_rates:
        assert f"on {context['word']} days (n={context['flagged_days']})" in report
        for rate in context["rates"]:
            line = f"      {rate['label']:<18}{rate['on_flagged']:>6}{'':14}{rate['on_other']:>6}"
            assert line in report


def test_weekly_trimp_agrees_with_session_load(athlete):
    weekly = views.weekly_summary(athlete, TODAY)
    sessions = athlete.get("session_load")
    totals = sessions.groupby(views.monday_of(sessions["date"]))["trimp"].sum()
    full = weekly[weekly["status"] == "full"]
    assert len(full) > 40
    for row in full.itertuples():
        assert row.load == pytest.approx(totals.get(row.start, 0.0)), row.start


def test_recovery_panel_keeps_a_row_per_date_and_leaves_gaps_open(athlete):
    first, last = TODAY - pd.Timedelta(days=89), TODAY
    frame = views.recovery_panel(athlete, "hrv_last_night_avg", first, last)
    assert len(frame) == 90 and frame["date"].iloc[0] == first
    assert frame["value"].isna().any(), "the nights without HRV stay as a gap"
    resting = views.recovery_panel(athlete, "rhr_bpm", first, last)
    assert pd.isna(resting["value"].iloc[-1]), "a day not finished is not on the chart"
    sleep = views.recovery_panel(athlete, "sleep_s", first, last)
    assert sleep["value"].dropna().between(3, 14).all(), "hours"
    battery = views.recovery_panel(athlete, "body_battery_max", first, last)
    assert battery["level"].isna().all(), "Body Battery has a score, never a level"


def test_values_without_a_baseline_have_no_band(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", db_dir=tmp_path / "local")
    write_processed(settings, TODAY, days=10)
    data = views.load_tables(settings.processed_dir)
    frame = views.recovery_panel(data, "hrv_last_night_avg", TODAY - pd.Timedelta(days=9), TODAY)
    assert frame["value"].notna().all() and frame["low"].isna().all()
    view = views.today_view(data, TODAY, CONFIG)
    assert {m["wording"] for m in view["night"]["metrics"]} == {"no baseline yet"}


@pytest.mark.parametrize(
    ("score", "level", "expected"),
    [
        (1.7, "notable", "lower than usual · notable (1.7)"),
        (2.4, "large", "lower than usual · large (2.4)"),
        (0.3, "none", "within your usual range (+0.3)"),
        (-1.0, "none", "within your usual range (-1.0)"),
        (-1.6, "none", "better than usual (-1.6)"),
    ],
)
def test_comparison_wording(score, level, expected):
    assert views._comparison("hrv_last_night_avg", score, level, 1.5) == expected


def test_check_in_first_rules(athlete, tmp_path):
    assert not views.watch_hidden(athlete, TODAY, shown_anyway=False), "checked in today"
    settings = Settings(data_dir=tmp_path / "data", db_dir=tmp_path / "local")
    write_processed(settings, TODAY, check_in_today=False)
    data = views.load_tables(settings.processed_dir)
    assert views.watch_hidden(data, TODAY, shown_anyway=False)
    assert not views.watch_hidden(data, TODAY, shown_anyway=True)
    later = TODAY + pd.Timedelta(days=1)
    assert not views.watch_hidden(data, later, shown_anyway=False), "nothing from that day yet"


def test_a_read_during_a_rebuild_is_retried_once(tmp_path, monkeypatch):
    path = tmp_path / "daily_load.parquet"
    pd.DataFrame({"a": [1]}).to_parquet(path)
    original = pd.read_parquet
    failures = [PermissionError("in use")]

    def flaky(*args, **kwargs):
        if failures:
            raise failures.pop()
        return original(*args, **kwargs)

    monkeypatch.setattr(pd, "read_parquet", flaky)
    found = views.load_tables(tmp_path, sleep=lambda _s: None)
    assert found.get("daily_load") is not None and found.busy == []

    failures += [PermissionError("in use"), PermissionError("in use")]
    found = views.load_tables(tmp_path, sleep=lambda _s: None)
    assert found.get("daily_load") is None and found.busy == ["daily_load"]
    assert not found.nothing_built


def test_a_missing_or_empty_table_is_none_and_an_empty_folder_is_nothing_built(tmp_path):
    assert views.load_tables(tmp_path).nothing_built
    pd.DataFrame({"date": pd.to_datetime([])}).to_parquet(tmp_path / "daily_flags.parquet")
    found = views.load_tables(tmp_path)
    assert found.get("daily_flags") is None and not found.nothing_built
    assert found.get("session_load") is None


# --- charts ----------------------------------------------------------------------------------


def _walk(spec):
    if isinstance(spec, dict):
        yield spec
        for value in spec.values():
            yield from _walk(value)
    elif isinstance(spec, list):
        for value in spec:
            yield from _walk(value)


def _layers_of(chart) -> list[dict]:
    return chart.to_dict()["layer"]


def _weekly_charts(athlete):
    weekly = views.weeks_in_range(views.weekly_summary(athlete, TODAY), "26 weeks", None)
    return weekly, [
        charts.weekly_load_chart(views.weekly_load_long(weekly), weekly),
        charts.time_on_feet_chart(views.time_on_feet_long(weekly), weekly),
        charts.zones_chart(views.zones_long(weekly), weekly),
        charts.tonnage_chart(views.tonnage_long(weekly), weekly),
        charts.week_bars(weekly, "distance_km", "Distance", "km"),
    ]


def _all_charts(athlete) -> list:
    _weekly, weekly_charts = _weekly_charts(athlete)
    first = TODAY - pd.Timedelta(days=89)
    nutrition = athlete.get("daily_nutrition")
    return [
        *weekly_charts,
        charts.load_trend_chart(views.load_trend(athlete, first, TODAY)),
        charts.recovery_chart(
            views.recovery_panel(athlete, "rhr_bpm", first, TODAY), "Resting HR", "bpm"
        ),
        charts.calories_chart(views.calorie_trends(nutrition)),
        charts.energy_balance_chart(views.energy_balance_weeks(nutrition)),
        charts.days_logged_chart(views.days_logged_weeks(nutrition)),
        charts.macros_chart(views.macro_trends(nutrition), "Macros"),
        charts.weight_chart(views.weight_trend(athlete)),
    ]


def test_one_row_per_week_in_range_with_unknown_weeks_kept(athlete):
    weekly = views.weekly_summary(athlete, TODAY)
    assert (weekly["start"].diff().dropna() == pd.Timedelta(days=7)).all()
    assert (weekly["status"] == "no_data").sum() >= 2, "the made-up gap"
    frame = views.load_trend(athlete, TODAY - pd.Timedelta(days=200), TODAY)
    assert len(frame) == 201 and frame["Last 7 days"].isna().any(), "null days keep their row"


def test_weeks_sit_on_a_time_axis_with_a_baseline_at_zero(athlete):
    weekly, _ = _weekly_charts(athlete)
    chart = charts.week_bars(weekly, "distance_km", "Distance", "km")
    bars = next(layer for layer in _layers_of(chart) if layer["mark"]["type"] == "bar")
    assert bars["encoding"]["x"]["type"] == "temporal"
    assert bars["encoding"]["x2"]["field"] == "end"
    assert bars["encoding"]["y2"] == {"datum": 0}


def test_a_week_without_data_gets_a_pale_column_not_a_gap(athlete):
    weekly, _ = _weekly_charts(athlete)
    assert (weekly["status"] == "no_data").any()
    chart = charts.week_bars(weekly, "distance_km", "Distance", "km")
    layers = _layers_of(chart)
    assert layers[0]["mark"]["type"] == "rect" and layers[0]["mark"]["color"] == charts.NO_DATA


def test_every_chart_has_one_y_axis(athlete):
    for chart in _all_charts(athlete):
        spec = chart.to_dict()
        assert "resolve" not in spec
        assert not any("resolve" in part for part in _walk(spec))


def test_a_groups_colour_survives_when_a_range_hides_another_group(athlete):
    weekly, _ = _weekly_charts(athlete)
    long = views.weekly_load_long(weekly)
    hidden = long[long["group"] != "Ride"]
    both = [charts.weekly_load_chart(frame, weekly).to_dict() for frame in (long, hidden)]
    scales = [
        next(p["scale"] for p in _walk(spec) if "scale" in p and p.get("field") == "group")
        for spec in both
    ]
    assert scales[0] == scales[1]
    assert scales[0]["domain"][:2] == ["Running", "Strength"]
    assert scales[0]["range"][:2] == [charts.BLUE, charts.ORANGE]


def test_above_and_below_the_estimate_are_blue_and_orange_not_red_and_green():
    assert set(charts.SIDE_COLORS.values()) == {charts.ORANGE, charts.BLUE}


def test_no_chart_field_holds_a_character_that_breaks_the_chart(athlete):
    # An apostrophe in a tooltip's field made the calories chart vanish, with no error at all.
    for chart in _all_charts(athlete):
        for part in _walk(chart.to_dict()):
            field = part.get("field")
            if isinstance(field, str):
                assert "'" not in field and "." not in field, field


def test_the_strip_and_the_watch_change_are_drawn_when_there_is_something_to_show(athlete):
    first = TODAY - pd.Timedelta(days=89)
    frame = views.recovery_panel(athlete, "rhr_bpm", first, TODAY)
    spans = views.flag_spans(athlete, first, TODAY)
    assert len(spans), "the made-up injury"
    switch = [TODAY - pd.Timedelta(days=30)]
    with_all = _layers_of(charts.recovery_chart(frame, "t", "bpm", spans=spans, switches=switch))
    none = _layers_of(charts.recovery_chart(frame, "t", "bpm"))
    assert len(with_all) == len(none) + 2
    empty = views.flag_spans(views.Tables(), first, TODAY)
    assert len(_layers_of(charts.recovery_chart(frame, "t", "bpm", spans=empty))) == len(none)


def test_body_battery_has_no_level_marks(athlete):
    first = TODAY - pd.Timedelta(days=89)
    frame = views.recovery_panel(athlete, "stress_avg", first, TODAY)
    assert frame["level"].notna().any()
    with_levels = _layers_of(charts.recovery_chart(frame, "t", "x"))
    without = _layers_of(charts.recovery_chart(frame, "t", "x", levels=False))
    assert len(with_levels) == len(without) + 1
    assert not any(layer["mark"].get("type") == "point" for layer in without)


def test_tooltips_never_show_the_word_null(athlete):
    # A tooltip prints a missing value as "null". The crosshair sits on every date, gaps included,
    # so its fields are text with a word for missing. Bars only have rows with values.
    hovers = 0
    for chart in _all_charts(athlete):
        spec = chart.to_dict()
        for layer in spec.get("layer", []):
            is_hover = layer["mark"].get("type") == "rule" and "condition" in layer["encoding"].get(
                "opacity", {}
            )
            if not is_hover:
                continue
            hovers += 1
            tips = [t for t in layer["encoding"]["tooltip"] if t["type"] != "temporal"]
            assert tips and all(t["type"] == "nominal" for t in tips)
            for row in spec["datasets"][layer["data"]["name"]]:
                assert all(row[t["field"]] is not None for t in tips)
    assert hovers == 5, "load trend, recovery, calories, macros and weight each have one"


def test_short_charts_are_tall_enough_to_keep_their_plot(athlete):
    # Chart height includes the title and legend, so a short one collapses to nothing.
    for chart in _all_charts(athlete):
        assert chart.to_dict()["height"] >= 150
