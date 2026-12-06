"""Recovery: what is away from my usual, and for how long?"""

import pandas as pd
import streamlit as st

from coach.analysis import views
from coach.app import charts, common

PANELS = (
    ("hrv_last_night_avg", "HRV, lower is worse", ".0f", True),
    ("rhr_bpm", "Resting HR, higher is worse", ".0f", True),
    ("sleep_s", "Sleep, shorter is worse", ".1f", True),
    ("stress_avg", "Stress, Garmin's score, higher is worse", ".0f", True),
    ("body_battery_max", "Body Battery peak, Garmin's composite: a score, no level", ".0f", False),
)

page = common.start_page("Recovery")
baseline = page.tables.get("recovery_baseline")
if baseline is None:
    st.info("No recovery data yet. Run `coach rebuild`.")
    st.stop()

hidden = common.check_in_gate(page)
last = page.yesterday if hidden else page.today
preset = common.range_control(views.RECOVERY_RANGES, views.DEFAULT_RECOVERY_RANGE, "recovery_range")
watch_start = views.current_watch_start(page.tables)
first, _ = views.days_range(preset, page.today, watch_start, baseline["date"].min())
spans = views.flag_spans(page.tables, first, last + pd.Timedelta(days=1))
switches = views.device_switches(page.tables, first, last) if preset == "All" else []

st.caption(
    "Thin line: each day. Thick line: 7-day median. Grey band: your usual, ± one spread, from the "
    f"{page.settings.recovery.baseline_days} days before each date. Circle: notable. Diamond: "
    "large. Dark strip along the top: injury or illness logged; no strip means nothing logged or "
    "not known. A gap: no value that night or day. Sleep and HRV on a date come from the night "
    "before that date's training."
)

for metric, title, number, levels in PANELS:
    frame = views.recovery_panel(page.tables, metric, first, last)
    common.chart_with_table(
        charts.recovery_chart(
            frame, title, views.METRIC_UNIT[metric], number, levels, spans, switches
        ),
        frame.assign(date=frame["date"].dt.date).rename(
            columns={
                "date": "Date",
                "value": "Value",
                "usual": "Usual",
                "low": "Usual minus one spread",
                "high": "Usual plus one spread",
                "trend": "7-day median",
                "score": "Score (+ = worse)",
                "level": "Level",
            }
        ),
    )
    if frame["usual"].isna().all():
        st.caption(
            "No baseline yet: it needs "
            f"{page.settings.recovery.baseline_min_values} values from one watch."
        )

st.subheader("Recent days")
recent = views.recent_days_table(page.tables, last)
if recent is not None:
    common.table(recent)
    st.caption(
        "* Day not finished, no score yet. HRV and resting HR count as one family, so one signal "
        "is not counted twice. Check-in levels use fixed cut-offs. Side by side, these are not "
        "reconciled."
    )

context = views.flagged_context(page.tables, last)
if context:
    with st.expander(f"Also present on flagged days, last 7 days ({len(context)})"):
        common.context_section(context)

with st.expander("What do these mean?"):
    st.markdown(
        "- **TRIMP:** a training load from heart rate: minutes, weighted so that harder minutes "
        "count more. Your HR max and resting HR set the scale.\n"
        "- **Usual:** the median of the days before a date, from the same watch.\n"
        "- **Spread:** how far values usually sit from that median (MAD × 1.4826).\n"
        "- **Score:** how many spreads a value sits from your usual. + is always worse than "
        "usual, − better.\n"
        f"- **Levels:** notable from {page.settings.recovery.notable:g} spreads, large from "
        f"{page.settings.recovery.large:g}. They describe a value against your own recent "
        "normal, nothing more.\n"
        f"- **Sustained:** the 7-day median at least {page.settings.recovery.sustained:g} spread "
        "away from where your usual stood before those 7 days.\n"
        "- **Zones:** share of heart-rate reserve: z1 below 60 %, z2 60–70 %, z3 70–80 %, "
        "z4 80–90 %, z5 from 90 %."
    )

common.footer()
