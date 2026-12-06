"""What every page shares: the safety guard, the tables, check-in first and small display helpers.

D44: the app reads `processed/*.parquet` and the config file, nothing else. This module and the
pages must never import the API client, keyring or the journal sync; a test checks that.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import pandas as pd
import streamlit as st

from coach.analysis import views
from coach.analysis.deviations import FOOTER
from coach.app.launch import LOCAL_ADDRESSES
from coach.config import ConfigError, Settings, load_settings

SHOW_ANYWAY_KEY = "show_todays_values_anyway"
STALE_DAYS = 7  # an age worth drawing the eye to in the "data up to" line


def current_date() -> pd.Timestamp:
    return pd.Timestamp(date.today())


def guard_problems() -> list[str]:
    """Why this server must not show health data (D45); empty if it may."""
    problems = []
    if st.get_option("server.address") not in LOCAL_ADDRESSES:
        problems.append("it may be reachable from other devices on the network")
    if st.get_option("browser.gatherUsageStats"):
        problems.append("usage statistics are on")
    return problems


def stop_unless_safe() -> None:
    """Fail closed: a plain `streamlit run` gets the right command and no data."""
    problems = guard_problems()
    if problems:
        st.error(f"This page shows no data: {'; '.join(problems)}. Start it with:")
        st.code("uv run coach dashboard", language=None)
        st.stop()


@dataclass
class Page:
    settings: Settings
    tables: views.Tables
    today: pd.Timestamp

    @property
    def yesterday(self) -> pd.Timestamp:
        return self.today - pd.Timedelta(days=1)


def start_page(title: str) -> Page:
    """Every page starts here: guard first, then a fresh read of the tables."""
    stop_unless_safe()
    st.title(title)
    try:
        settings = load_settings()
    except ConfigError as problem:
        st.error(str(problem))
        st.stop()
    tables = views.load_tables(settings.processed_dir)
    if tables.nothing_built:
        st.info("No processed data yet. Run `coach fetch` or `coach rebuild`.")
        st.stop()
    if tables.busy:
        st.warning("A rebuild is replacing some tables right now. Reload this page in a moment.")
    return Page(settings, tables, current_date())


def footer() -> None:
    st.caption(FOOTER)


def freshness_line(rows: list[dict]) -> None:
    """What the data is up to, per source (a page that hid this would mislead)."""
    parts = []
    for row in rows:
        age = row["age_days"]
        text = row["text"]
        parts.append(
            f"{row['source']} **{text}**"
            if age and age >= STALE_DAYS
            else f"{row['source']} {text}"
        )
    st.info("Data up to: " + " · ".join(parts), icon=":material/schedule:")


def todays_values_hidden(page: Page) -> bool:
    """D48: today's watch values wait for today's check-in, or for "Show anyway"."""
    shown = bool(st.session_state.get(SHOW_ANYWAY_KEY, False))
    return views.watch_hidden(page.tables, page.today, shown)


def check_in_gate(page: Page) -> bool:
    """The message and the one button, on any page with today's values. True while hidden."""
    if not todays_values_hidden(page):
        return False
    with st.container(border=True):
        st.markdown(
            "**Check-in first.** Today's watch values wait for your morning check-in, so your "
            "rating is not anchored to the watch. Logged it already? Run `coach journal sync`."
        )
        if st.button("Show anyway", key="show_anyway"):
            st.session_state[SHOW_ANYWAY_KEY] = True
            st.rerun()
        st.caption("Show anyway counts as seeing Garmin's scores for that morning's check-in.")
    return True


def referee_section(page: Page) -> None:
    """The referee's card (M9) as the phone shows it: the newest card made for today, resolved
    with today's synced check-in. It waits for the check-in, as on the phone, since it uses the
    answers. Nothing at all while the referee has made no card."""
    if page.tables.get("referee") is None:
        return
    found = views.referee_card(page.tables, page.today)
    with st.container(border=True):
        st.markdown(f"**Referee, {views.day_text(page.today)}**")
        if found is None:
            st.markdown(
                "No card for today yet. `coach today` makes one, and so does `coach update`."
            )
            return
        shown = bool(st.session_state.get(SHOW_ANYWAY_KEY, False))
        if not views.has_check_in(page.tables, page.today) and not shown:
            st.markdown(
                "Today's card waits for your check-in: it uses your answers. Logged it on the "
                "phone? Run `coach journal sync`."
            )
            return
        card = found["card"]
        running, strength = card["running"], card["strength"]
        st.markdown(f"**Running.** {running['text']}")
        if running["heads_up"]:
            st.caption(running["heads_up"])
        st.markdown(f"**Climbing.** {card['climbing']}")
        st.markdown(f"**Strength.** {strength['text']}")
        extra = [*strength["parts"], *([strength["leg_rule"]] if strength["leg_rule"] else [])]
        for line in [*extra, *([strength["micro"]] if strength.get("micro") else [])]:
            st.caption(line)
        made = pd.Timestamp(found["made_at"])
        lines = [*card["info"], f"Made {views.day_text(made)} {made:%H:%M}."]
        st.caption(" ".join(lines))
        for line in card["footer"]:
            st.caption(line)


def range_control(options: dict, default: str, key: str) -> str:
    choice = st.segmented_control(
        "Range", list(options), default=default, key=key, label_visibility="collapsed"
    )
    return choice or default


def table(frame: pd.DataFrame, **kwargs) -> None:
    st.dataframe(frame, hide_index=True, width="stretch", **kwargs)


def chart_with_table(chart, frame: pd.DataFrame | None = None, label: str = "Table view") -> None:
    """Every chart has a table view: the values must never depend on seeing the colours."""
    st.altair_chart(chart, width="stretch")
    if frame is not None:
        with st.expander(label):
            table(frame)


def context_section(views_found: list[dict]) -> None:
    """What was present on flagged days, with rates (D42). Present, never a cause."""
    for found in views_found:
        heading = f"**Also present on {views.day_text(found['date'])}**, {found['label']} flagged"
        if found["rates"] and found["too_few_days"]:
            names = ", ".join(rate["label"] for rate in found["rates"])
            st.markdown(f"{heading}: {names} (too few {found['word']} days to compare rates)")
        elif found["rates"]:
            st.markdown(heading)
            table(
                pd.DataFrame(found["rates"]).rename(
                    columns={
                        "label": "Present that day",
                        "on_flagged": f"On {found['word']} days (n={found['flagged_days']})",
                        "on_other": "On other days",
                    }
                )
            )
        if found["logged"]:
            st.markdown(f"{heading}: {', '.join(found['logged'])}")
