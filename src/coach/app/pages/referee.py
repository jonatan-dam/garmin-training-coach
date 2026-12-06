"""Referee: how the cards fitted Garmin's running and the lifting together (M9): MacroFactor's
program until the strength planner's switch, the app's own planner from it (M15, D106)."""

import streamlit as st

from coach.analysis import views
from coach.app import common
from coach.recommend.texts import FOOTER as REFEREE_FOOTER

page = common.start_page("Referee")
settings = page.settings.referee.settings
st.caption(
    "Garmin's suggestions plan the running. MacroFactor's program planned the lifting until the "
    "strength planner's switch; from it the app's own planner does. The referee changes them "
    "only on facts they cannot see: your check-in, the other sport, Garmin's phase and "
    "climbing. You apply its cards by hand."
)

if page.tables.get("referee") is None:
    st.info(
        "No referee cards yet. `coach today` makes one; `coach update` makes them each time it "
        "runs once `[referee] enabled = true` is in config.toml."
    )
    st.stop()

last = views.last_referee_date(page.tables)
st.markdown(f"Cards up to **{views.day_text(last)}**. `coach rebuild` refreshes this page's table.")
common.referee_section(page)

st.subheader("This week")
week = views.referee_week(page.tables, page.today)
if week is None:
    st.markdown("No card this week yet.")
else:
    common.table(week)
    st.caption(
        "For each day, the card that counts: the first one shown with that day's check-in, "
        "otherwise the last one made by the end of the day, without a check-in."
    )

st.subheader("The last 8 weeks")
weeks = views.referee_weeks(
    page.tables, page.today, settings.easy_workout, settings.hills_workout, weeks=8
)
if weeks is None:
    st.markdown("No cards in the last 8 weeks.")
else:
    common.table(weeks)
    st.caption(
        "Changed: days when the card changed Garmin's suggestion or the planned strength "
        "session. Strength steps: before the switch one step is one set fewer per exercise "
        "than MacroFactor plans, never below 1 set; from it the steps choose the planner's "
        "rung. Climb: "
        "runs and hikes, against the target the week's cards used. Runs with the generic "
        "workouts come from the workout's name, once the activity is fetched."
    )

st.subheader("Settings in use")
common.table(views.referee_settings_table(settings))
st.caption(
    "The amounts are judgement, not yet tested on you (M12). Try a change on past cards with "
    "`coach referee replay --set name=value`, record why with `coach referee note`, and review "
    "with `coach referee review`."
)
for line in REFEREE_FOOTER:
    st.caption(line)
