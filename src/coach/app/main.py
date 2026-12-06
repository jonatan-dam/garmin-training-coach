"""The dashboard's entry point: `coach dashboard` runs this with Streamlit. Guard and navigation."""

from pathlib import Path

import streamlit as st

from coach.app.common import stop_unless_safe

PAGES = Path(__file__).with_name("pages")

st.set_page_config(page_title="Coach", layout="wide", initial_sidebar_state="expanded")
stop_unless_safe()
st.navigation(
    [
        st.Page(PAGES / "today.py", title="Today", default=True),
        st.Page(PAGES / "referee.py", title="Referee"),
        st.Page(PAGES / "training.py", title="Training"),
        st.Page(PAGES / "recovery.py", title="Recovery"),
        st.Page(PAGES / "check_ins.py", title="Check-ins"),
        st.Page(PAGES / "nutrition.py", title="Nutrition and weight"),
        st.Page(PAGES / "data.py", title="Data"),
    ]
).run()
