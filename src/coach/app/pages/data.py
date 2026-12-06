"""Data: can I trust this?"""

import pandas as pd
import streamlit as st

from coach.analysis import views
from coach.app import common

page = common.start_page("Data")
hidden = common.todays_values_hidden(page)

st.subheader("Each source")
rows = views.data_freshness(page.tables, page.today)
common.table(
    pd.DataFrame(
        {
            "Source": [r["source"] for r in rows],
            "Up to": [r["text"] for r in rows],
            "Age (days)": pd.array([r["age_days"] for r in rows], dtype="Int64"),
            "To update": [r["command"] for r in rows],
        }
    )
)

st.subheader("Coverage per year and device")
coverage = views.coverage_table(page.tables)
if coverage is None:
    st.markdown("Not built yet. Run `coach rebuild`.")
else:
    common.table(coverage)

st.subheader("Validation")
counts = views.validation_counts(page.tables)
if counts is None:
    st.markdown("No issues found, or not built yet.")
else:
    common.table(counts)
    report = views.validation_rows(page.tables, page.today if hidden else None)
    with st.expander(f"All rows ({len(report)})"):
        common.table(report)

unknown = views.unknown_activity_types(page.tables)
st.subheader("Unknown activity types")
if unknown is None or unknown.empty:
    st.markdown("None. Every activity type has a group.")
else:
    common.table(unknown)
    st.caption("Counted as Other. Add a type to `[load.sport_groups]` in `config.toml` to move it.")

st.subheader("Settings in use")
common.table(views.settings_table(page.settings))
