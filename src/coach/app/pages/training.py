"""Training: what have I done, and how is it changing?"""

import altair as alt
import pandas as pd
import streamlit as st

from coach.analysis import views
from coach.app import charts, common

page = common.start_page("Training")
weekly_all = views.weekly_summary(page.tables, page.today)
if weekly_all is None:
    st.info("No training data yet. Run `coach fetch` or `coach rebuild`.")
    st.stop()

watch_start = views.current_watch_start(page.tables)
preset = common.range_control(views.TRAINING_RANGES, views.DEFAULT_TRAINING_RANGE, "training_range")
weekly = views.weeks_in_range(weekly_all, preset, watch_start)
first, last = weekly["start"].iloc[0], page.today
spans = views.flag_spans(page.tables, first, last)
switches = views.device_switches(page.tables, first, last) if preset == "All" else []

common.chart_with_table(
    charts.weekly_load_chart(views.weekly_load_long(weekly), weekly, spans, switches),
    views.weekly_load_table(weekly),
)
trend = views.load_trend(page.tables, first, last)
common.chart_with_table(
    charts.load_trend_chart(trend, spans, switches), trend.assign(date=trend["date"].dt.date)
)

st.subheader("Running")
running = views.weekly_running_table(weekly)
common.chart_with_table(
    charts.week_bars(weekly, "time_ran_h", "Time ran per week", "hours", ".1f", spans, switches),
)
common.chart_with_table(
    charts.time_on_feet_chart(views.time_on_feet_long(weekly), weekly, spans, switches),
)
columns = st.columns(3)
for column, (field, title, unit) in zip(
    columns,
    (
        ("distance_km", "Distance per week", "km"),
        ("climb_m", "Climb per week", "m"),
        ("longest_min", "Longest run", "min"),
    ),
    strict=True,
):
    with column:
        st.altair_chart(
            charts.week_bars(weekly, field, title, unit, ".0f", spans, switches), width="stretch"
        )
treadmill = int(weekly["treadmill_runs"].sum())
st.caption(
    "No bar: no run that week, the watch was worn. Pale column: no watch data. Faded: week so far. "
    "Dark strip along the top: injury or illness logged; no strip means nothing logged or not "
    f"known. Treadmill runs add no climb: {treadmill} in this range."
)
with st.expander("Table view: running"):
    common.table(running)
common.chart_with_table(
    charts.zones_chart(views.zones_long(weekly), weekly, switches),
    views.weekly_zones_table(weekly),
)

st.subheader("Strength")
strength = views.weekly_strength_table(weekly)
without_sets = int((weekly["sessions_without_sets"].fillna(0) > 0).sum())
left, right = st.columns(2)
with left:
    st.altair_chart(
        charts.week_bars(
            weekly,
            "sets",
            "Working sets per week",
            "sets",
            ".1f",
            switches=switches,
            height=250,
            extra_tooltip=[
                alt.Tooltip("sessions_without_sets:Q", title="Sessions without set data"),
            ],
        ),
        width="stretch",
    )
with right:
    tonnage = views.tonnage_long(weekly)
    if weekly["mf_tonnage_lower_kg"].notna().any():
        st.altair_chart(charts.tonnage_chart(tonnage, weekly, switches), width="stretch")
    else:
        st.altair_chart(
            charts.week_bars(
                weekly,
                "tonnage_kg",
                "Tonnage per week",
                "kg",
                ",.0f",
                switches=switches,
                height=250,
            ),
            width="stretch",
        )
        if page.tables.get("mf_workouts") is None:
            st.caption("No MacroFactor workouts imported. Run `coach import-macrofactor`.")
        else:
            st.caption("For lower and upper body, run `coach exercises`, then `coach rebuild`.")
with st.expander("Table view"):
    common.table(strength)
st.caption(
    "Sets come from MacroFactor. Tonnage is weight × reps as logged; calisthenics lifts include "
    "body weight and other lifts do not. "
    f"Weeks in this range with a strength session without set data: {without_sets} "
    "(those sessions are unknown, not 0)."
)

st.subheader("Sets per muscle")
muscles, last_muscle_date = views.muscle_sets_table(page.tables)
if muscles is None:
    st.markdown("Not imported: run `coach import-macrofactor` with a food-log export.")
else:
    age = int((page.today - last_muscle_date).days)
    st.caption(
        f"MacroFactor's own counting: a primary muscle gets 1 per set, a secondary one 0.5. The "
        f"export ends {views.date_text(last_muscle_date)} ({views.age_text(age)}). A blank week: "
        "no workout in the export."
    )
    week_columns = [c for c in muscles.columns if c != "Muscle"]
    top = float(pd.to_numeric(muscles[week_columns].stack(), errors="coerce").max() or 1.0)

    def shade(value) -> str:
        if pd.isna(value) or value == 0:
            return ""
        # One hue, light to dark. Text stays dark on the lighter steps and white on the darkest.
        strength = min(float(value) / top, 1.0)
        red, green, blue = (
            round(start + (end - start) * strength)
            for start, end in ((238, 42), (245, 120), (253, 214))
        )
        ink = "color: #ffffff;" if strength > 0.6 else ""
        return f"background-color: rgb({red}, {green}, {blue}); {ink}"

    styled = muscles.style.map(shade, subset=week_columns).format(
        "{:g}", subset=week_columns, na_rep=""
    )
    common.table(styled)

st.subheader("Sessions")
sports = views.sports_present(page.tables)
sport = st.selectbox("Sport", ["All sports", *sports], index=0, key="session_sport")
sessions = views.session_table(page.tables, first, last, None if sport == "All sports" else sport)
if sessions is not None:
    common.table(sessions)
