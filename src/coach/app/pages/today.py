"""Today: how do I compare with my usual, and how has the last week been?"""

import streamlit as st

from coach.analysis import views
from coach.app import common

page = common.start_page("Today")
view = views.today_view(page.tables, page.today, page.settings.recovery)
st.markdown(f"**{view['today_text']}**")
common.freshness_line(view["freshness"])
hidden = common.check_in_gate(page)
common.referee_section(page)


def show_metric(metric: dict) -> None:
    usual = f"usual {metric['usual_text']} · " if metric["score"] is not None else ""
    st.metric(
        metric["label"],
        metric["text"],
        f"{usual}{metric['wording']}",
        delta_color="off",
        delta_arrow="off",
    )


left, middle, right = st.columns(3)
with left:
    st.subheader("Your check-in")
    if view["check_in"] is None:
        st.markdown("No check-in synced for today. Run `coach journal sync`.")
    else:
        answers = view["check_in"]["answers"]
        first, second = st.columns(2)
        for number, answer in enumerate(answers[:-1]):
            (first if number % 2 == 0 else second).metric(answer["label"], answer["text"])
        st.markdown(f"Illness or injury: **{answers[-1]['text']}**")
        if view["check_in"]["crossed"]:
            st.caption(f"Cut-offs crossed: {view['check_in']['crossed']}.")
with middle:
    night = view["night"]
    if hidden:
        st.subheader("Last night, from the watch")
        st.markdown("Waiting for your check-in.")
    elif night is None:
        st.subheader("Last night, from the watch")
        st.markdown("No sleep or HRV yet. Run `coach fetch`.")
    else:
        st.subheader(night["heading"])
        if night["age_days"]:
            st.markdown("Old data: run `coach fetch`.")
        for metric in night["metrics"]:
            show_metric(metric)
        if night["garmin_hrv_status"]:
            st.caption(
                f"Garmin's HRV status: {night['garmin_hrv_status']} (an input, not ground truth)."
            )
with right:
    whole_day = view["whole_day"]
    if hidden:
        st.subheader("Yesterday, whole day")
        st.markdown("Waiting for your check-in.")
    elif whole_day is None:
        st.subheader("Yesterday, whole day")
        st.markdown("No resting HR or stress yet. Run `coach fetch`.")
    else:
        st.subheader(whole_day["heading"])
        for metric in whole_day["metrics"]:
            show_metric(metric)
        st.caption("Stress is Garmin's own score: an input, not ground truth.")
    if not hidden and view["unfinished"]:
        parts = ", ".join(f"{m['label']} {m['text']}" for m in view["unfinished"])
        st.caption(f"Today so far: {parts}. Day not finished, no score yet.")

if not hidden:
    common.context_section(view["context"])

if view["today_sessions"]:
    st.subheader("Done today")
    for session in view["today_sessions"]:
        parts = [session["duration_text"], session["distance_text"], session["climb_text"]]
        parts = [p for p in parts if p] + [f"TRIMP {session['trimp_text']}"]
        st.markdown(f"**{session['sport']}**: {' · '.join(parts)}")

window = view["window"]
st.subheader(window["heading"])
if not window["items"]:
    st.markdown("No training data yet. Run `coach fetch`.")
else:
    if window["stale"]:
        st.markdown("Old data: run `coach fetch`.")
    for start in range(0, len(window["items"]), 4):
        columns = st.columns(4)
        for column, item in zip(columns, window["items"][start : start + 4], strict=False):
            column.metric(
                item["label"], item["text"], item["compare"], delta_color="off", delta_arrow="off"
            )
            if item["note"]:
                column.caption(item["note"])

common.footer()
