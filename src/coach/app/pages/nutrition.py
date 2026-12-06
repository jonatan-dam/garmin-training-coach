"""Nutrition and weight: what is the trend? Trends only, no single-day figures (D31)."""

import streamlit as st

from coach.analysis import nutrition_review, views
from coach.app import charts, common

page = common.start_page("Nutrition and weight")
nutrition = page.tables.get("daily_nutrition")
weights = views.weight_trend(page.tables)
if nutrition is None and weights is None:
    st.info("Nothing imported from MacroFactor. Export it and run `coach import-macrofactor`.")
    st.stop()

preset = common.range_control(views.NUTRITION_RANGES, views.DEFAULT_NUTRITION_RANGE, "food_range")
if nutrition is None:
    st.markdown("No food log imported. Run `coach import-macrofactor`.")
else:
    last = views.last_food_date(page.tables)
    age = int((page.today - last).days)
    export = nutrition["export_ts"].iloc[0]
    st.warning(
        f"Food log ends {views.date_text(last)} ({views.age_text(age)}); exported "
        f"{views.date_text(export)}. To update: export from MacroFactor and run "
        "`coach import-macrofactor`."
    )
    calories = views.since(views.calorie_trends(nutrition), preset)
    common.chart_with_table(
        charts.calories_chart(calories), calories.assign(date=calories["date"].dt.date)
    )
    balance = views.since(views.energy_balance_weeks(nutrition), preset, "start")
    if balance["average"].notna().any():
        common.chart_with_table(
            charts.energy_balance_chart(balance),
            balance.assign(start=balance["start"].dt.date).drop(columns=["end"]),
        )
    else:
        st.markdown("No weeks to compare with MacroFactor's estimate: a week needs 5 logged days.")
    st.caption(
        "Average per logged day; a week needs at least 5. Both numbers are estimates, and "
        "MacroFactor's comes from its own model, which uses your logged food and weight, so the "
        "two are not independent. The latest export wins, so past weeks can shift when "
        "MacroFactor revises its estimates."
    )
    logged = views.since(views.days_logged_weeks(nutrition), preset, "start")
    common.chart_with_table(
        charts.days_logged_chart(logged),
        logged.assign(start=logged["start"].dt.date).drop(columns=["end"]),
    )
    macros = views.since(views.macro_trends(nutrition), preset)
    latest = macros["complete_share"].dropna()
    share = f"{latest.iloc[-1]:.0%}" if len(latest) else "-"
    common.chart_with_table(
        charts.macros_chart(
            macros,
            f"Protein, carbs and fat, 28-day average: at least this much "
            f"(macros complete on {share} of the latest 28 days)",
        ),
        macros.assign(date=macros["date"].dt.date).rename(
            columns={"complete_share": "Share of days with complete macros"}
        ),
    )

st.subheader("Weight")
if weights is None:
    st.markdown("No weigh-ins yet. Run `coach import-macrofactor` or `coach fetch`.")
else:
    shown = views.since(weights, preset)
    common.chart_with_table(charts.weight_chart(shown), shown.assign(date=shown["date"].dt.date))

st.caption(
    "Trends only, no single-day figures. Protein, carbs and fat are lower bounds on days with "
    "quick-added calories."
)

# D71: food and recovery side by side, for looking at trends. Nothing here reaches Today, the
# phone or the referee's card.
st.subheader("Food and recovery, week by week")
weeks = views.food_recovery_weeks(page.tables, page.today)
if weeks is None:
    st.markdown("No food log imported, so there is nothing to set beside recovery yet.")
    st.stop()
shown = views.since(weeks, preset, "start")
if shown.empty:
    st.markdown("No finished week with food or recovery values yet.")
else:
    switches = views.device_switches(page.tables, shown["start"].min(), shown["end"].max())
    common.chart_with_table(
        charts.food_recovery_chart(shown, switches), views.food_recovery_table(shown)
    )
missing = views.food_recovery_missing(shown, nutrition) if len(shown) else []
st.caption(
    "Weeks run Monday to Sunday, and a week needs 5 days with a value. Each night's HRV, and the "
    "next day's resting HR, follow that day's food."
    + (f" No values in these weeks for: {', '.join(missing)}." if missing else "")
)

review = nutrition_review.food_recovery_review(
    nutrition,
    page.tables.get("recovery_baseline"),
    page.tables.get("daily_load"),
    page.tables.get("nutrition_export_changes"),
    page.settings.recovery.baseline_days,
)
st.markdown("**The review's questions, on the whole food log** (`coach nutrition review`)")
for line in review.header:
    st.caption(line)
for section in review.sections:
    st.markdown(f"**{section.question}. {section.title}**")
    common.table(nutrition_review.section_table(section))
    for line in section.lines:
        st.caption(line)
for line in review.footer:
    st.caption(line)
