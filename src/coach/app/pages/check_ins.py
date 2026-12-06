"""Check-ins: what did I report, and does it match the watch?"""

import streamlit as st

from coach.analysis import views
from coach.app import common

page = common.start_page("Check-ins")
counts = views.entry_counts(page.tables)
if counts["check_ins"] == 0 and counts["session_entries"] == 0:
    st.info("No journal entries yet. Log them on the phone, then run `coach journal sync`.")
    st.stop()

differences, review = counts["milestones"]
st.markdown(
    f"**{counts['check_ins']} check-ins, {counts['session_entries']} session entries.** "
    f"Differences from usual need {differences['needed']} check-ins "
    f"({'reached' if differences['reached'] else 'not yet'}); the review of the baseline window "
    f"needs {review['needed']} ({'reached' if review['reached'] else 'not yet'})."
)

st.subheader("Check-ins beside the watch")
st.caption(
    "Side by side and not reconciled: neither is ground truth. The watch's levels compare each "
    "value with your own recent normal; the check-in's cut-offs are fixed."
)
answers = views.check_in_table(page.tables, page.today)
if answers is not None:
    common.table(answers)
notes = views.check_in_notes(page.tables, page.today)
if notes is not None and len(notes):
    with st.expander(f"Notes ({len(notes)})"):
        common.table(notes)

st.subheader("Session entries")
entries = views.session_entries_table(page.tables, page.today)
if entries is None:
    st.markdown("None yet.")
else:
    common.table(entries.drop(columns="Notes"))
    written = entries[entries["Notes"].notna()]
    if len(written):
        with st.expander(f"Notes ({len(written)})"):
            common.table(written[["Date", "Sport", "Notes"]])

common.footer()
