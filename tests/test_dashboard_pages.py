"""M8: every page, in every missing-data case, and the safety rules. All data is made up."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest
from streamlit import config as streamlit_config
from streamlit.testing.v1 import AppTest

from coach.analysis import nutrition_review, views
from coach.analysis.deviations import FOOTER
from coach.app import launch
from coach.cli import main as cli_main
from coach.config import Settings
from tests.dashboard_data import write_config, write_processed
from tests.test_recovery import CAUSAL

TODAY = pd.Timestamp("2026-11-04")
PAGES_DIR = Path(launch.MAIN_SCRIPT).with_name("pages")
PAGE_NAMES = ("today", "referee", "training", "recovery", "check_ins", "nutrition", "data")
SCORE_PAGES = ("today", "recovery", "check_ins")
SCENARIOS = {
    "full": {},
    "no_referee": {"referee": False},
    "no_macrofactor": {"macrofactor": False},
    "no_journal": {"journal": False},
    "no_injury_periods": {"periods": False},
    "no_exercise_list": {"exercises": False},
    "single_day": {"days": 1},
    "data_3_days_old": {"data_ends_days_ago": 3},
    "no_check_in_today": {"check_in_today": False},
    "no_hrv": {"hrv": False},  # M10: a watch without HRV
    "single_week": {"days": 7, "food_ends_days_ago": 3},  # M10: one finished week
    "nothing_built": None,
}


@pytest.fixture(scope="module")
def folders(tmp_path_factory) -> dict[str, Path]:
    made = {}
    for name, options in SCENARIOS.items():
        folder = tmp_path_factory.mktemp(name)
        write_config(folder)
        if options is not None:
            settings = Settings(data_dir=folder / "TrainingData", db_dir=folder / "local")
            write_processed(settings, TODAY, **options)
        made[name] = folder
    return made


@pytest.fixture
def safe_server():
    """The settings `coach dashboard` passes, as a test server has none of them."""
    keys = {"server.address": "localhost", "browser.gatherUsageStats": False}
    before = {key: streamlit_config.get_option(key) for key in keys}
    for key, value in keys.items():
        streamlit_config.set_option(key, value)
    yield
    for key, value in before.items():
        streamlit_config.set_option(key, value)


@pytest.fixture
def run_page(folders, safe_server, monkeypatch):
    def run(name: str, scenario: str = "full", state: dict | None = None) -> AppTest:
        monkeypatch.setenv("COACH_CONFIG", str(folders[scenario] / "config.toml"))
        monkeypatch.setattr("coach.app.common.current_date", lambda: TODAY)
        app = AppTest.from_file(str(PAGES_DIR / f"{name}.py"), default_timeout=120)
        for key, value in (state or {}).items():
            app.session_state[key] = value
        return app.run()

    return run


def text_of(app: AppTest) -> list[str]:
    """Every string a page renders: text, labels, table headers and cells, chart titles."""
    found = []
    for kind in (
        "title",
        "header",
        "subheader",
        "markdown",
        "caption",
        "info",
        "warning",
        "error",
        "code",
    ):
        found += [str(item.value) for item in getattr(app, kind)]
    found += [item.label for item in app.button]
    found += [item.label for item in app.expander]
    for metric in app.metric:
        found += [metric.label, str(metric.value), str(metric.delta)]
    for frame in app.dataframe:
        value = frame.value
        data = value.data if hasattr(value, "data") else value
        found += [str(c) for c in data.columns]
        found += [str(v) for v in data.to_numpy().ravel() if isinstance(v, str)]
    for chart in app.get("vega_lite_chart"):
        found.append(json.dumps(json.loads(chart.proto.spec).get("title", "")))
    return found


def joined(app: AppTest) -> str:
    return "\n".join(text_of(app))


def metric_labels(app: AppTest) -> list[str]:
    return [m.label for m in app.metric]


def table_with(app: AppTest, column: str) -> pd.DataFrame:
    return next(f.value for f in app.dataframe if column in f.value.columns)


# --- every page, every case ------------------------------------------------------------------


@pytest.mark.parametrize("scenario", SCENARIOS)
@pytest.mark.parametrize("name", PAGE_NAMES)
def test_every_page_runs_in_every_case(run_page, name, scenario):
    app = run_page(name, scenario)
    assert not app.exception, [e.message for e in app.exception]
    assert [t.value for t in app.title], "the page got as far as its title"


def test_the_navigation_opens_on_today(folders, safe_server, monkeypatch):
    monkeypatch.setenv("COACH_CONFIG", str(folders["full"] / "config.toml"))
    monkeypatch.setattr("coach.app.common.current_date", lambda: TODAY)
    app = AppTest.from_file(str(launch.MAIN_SCRIPT), default_timeout=120).run()
    assert not app.exception and app.title[0].value == "Today"
    assert "Recovery" in metric_labels(app)


# --- empty states ----------------------------------------------------------------------------


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_nothing_built_names_the_command_and_shows_no_figures(run_page, name):
    app = run_page(name, "nothing_built")
    assert "coach fetch" in joined(app) and "coach rebuild" in joined(app)
    assert not app.metric and not app.dataframe and not app.get("vega_lite_chart")


def test_no_macrofactor_leaves_other_pages_unaffected(run_page):
    nutrition = run_page("nutrition", "no_macrofactor")
    assert "coach import-macrofactor" in joined(nutrition)
    assert not nutrition.get("vega_lite_chart")
    training = run_page("training", "no_macrofactor")
    assert len(training.get("vega_lite_chart")) == 10, "load and running do not need MacroFactor"
    assert "coach import-macrofactor" in joined(training)
    today = run_page("today", "no_macrofactor")
    assert "Food log not imported" in joined(today) and "HRV" in metric_labels(today)


def test_no_journal_says_how_to_add_it(run_page):
    assert "coach journal sync" in joined(run_page("check_ins", "no_journal"))
    today = run_page("today", "no_journal", {"show_todays_values_anyway": True})
    assert "No check-in synced for today" in joined(today)
    assert "HRV" in metric_labels(today), "the watch's values still show after Show anyway"


def test_no_exercise_list_shows_tonnage_as_logged_and_names_the_command(run_page):
    app = run_page("training", "no_exercise_list")
    assert "coach exercises" in joined(app)
    assert len(app.get("vega_lite_chart")) == 10


def test_a_single_day_shows_no_baseline_yet(run_page):
    assert "no baseline yet" in joined(run_page("today", "single_day"))


def test_old_data_is_named_with_its_age_and_the_command(run_page):
    text = joined(run_page("today", "data_3_days_old"))
    assert "Last night" not in text and "Yesterday" not in text
    assert "The night before Sun 1 Nov (3 days ago)" in text
    assert "Sun 1 Nov, whole day (3 days ago)" in text
    assert "7 days up to Sun 1 Nov (3 days ago)" in text
    assert "coach fetch" in text


def test_a_table_being_rewritten_says_so(run_page, monkeypatch):
    failures = [PermissionError("in use")] * 2
    original = pd.read_parquet

    def flaky(path, **kwargs):
        if Path(path).name == "session_load.parquet" and failures:
            raise failures.pop()
        return original(path, **kwargs)

    monkeypatch.setattr(pd, "read_parquet", flaky)
    assert "Reload this page" in joined(run_page("today"))


# --- what the Today page shows ---------------------------------------------------------------


def test_today_with_a_check_in_shows_everything_directly(run_page):
    app = run_page("today")
    labels = metric_labels(app)
    for label in ("Recovery", "Life stress", "HRV", "Sleep", "Resting HR", "Stress"):
        assert label in labels
    assert "Body Battery" not in labels, "no level on Today; today's value is text"
    text = joined(app)
    assert "Check-in first" not in text and not app.button
    assert "Last night, from the watch" in text and "Yesterday, whole day" in text
    assert "Day not finished, no score yet" in text
    assert "Garmin's HRV status" in text
    assert "Last 7 full days" in text and "Done today" in text


# --- check-in first (D48) --------------------------------------------------------------------


def test_todays_scores_wait_for_the_check_in_on_today(run_page):
    app = run_page("today", "no_check_in_today")
    labels = metric_labels(app)
    for label in ("HRV", "Sleep", "Resting HR", "Stress"):
        assert label not in labels, label
    text = joined(app)
    assert "Check-in first" in text and "coach journal sync" in text
    assert "Waiting for your check-in" in text
    assert "Day not finished" not in text and "Body Battery" not in text
    assert "Load (TRIMP)" in labels, "training totals stay visible"
    assert "seeing Garmin's scores" in text
    assert [b.label for b in app.button] == ["Show anyway"]


def test_show_anyway_reveals_them_and_lasts_for_the_session(run_page):
    app = run_page("today", "no_check_in_today")
    app.button[0].click().run()
    assert not app.exception and "HRV" in metric_labels(app)
    assert "Check-in first" not in joined(app)
    assert app.session_state["show_todays_values_anyway"] is True


def _latest_date(app: AppTest, column: str = "Date") -> pd.Timestamp:
    frames = [f.value for f in app.dataframe if column in f.value.columns]
    return max(pd.Timestamp(d) for frame in frames for d in frame[column])


def test_todays_values_appear_on_no_page_until_show_anyway(run_page):
    hidden = run_page("recovery", "no_check_in_today")
    assert "Check-in first" in joined(hidden)
    assert _latest_date(hidden) == TODAY - pd.Timedelta(days=1)
    specs = [c.proto.spec for c in hidden.get("vega_lite_chart")]
    assert specs and not any(TODAY.date().isoformat() in spec for spec in specs)

    shown = run_page("recovery", "no_check_in_today", {"show_todays_values_anyway": True})
    assert "Check-in first" not in joined(shown)
    assert _latest_date(shown) == TODAY


def test_the_check_ins_page_holds_no_watch_row_for_today_without_a_check_in(run_page):
    app = run_page("check_ins", "no_check_in_today")
    assert _latest_date(app) == TODAY - pd.Timedelta(days=1)


def test_the_data_page_hides_todays_wellness_rows_while_hidden(run_page, folders):
    report_path = folders["no_check_in_today"] / "TrainingData/processed/validation_report.parquet"
    report = pd.read_parquet(report_path)
    extra = pd.DataFrame(
        [["daily_wellness", "implausible", TODAY.date().isoformat(), "rhr_bpm", "130", "x"]],
        columns=report.columns,
    ).astype("string")
    pd.concat([report, extra], ignore_index=True).to_parquet(report_path)
    try:
        hidden = table_with(run_page("data", "no_check_in_today"), "detail")
        assert "rhr_bpm" not in set(hidden.loc[hidden["key"] == TODAY.date().isoformat(), "column"])
        shown = table_with(
            run_page("data", "no_check_in_today", {"show_todays_values_anyway": True}), "detail"
        )
        assert "rhr_bpm" in set(shown.loc[shown["key"] == TODAY.date().isoformat(), "column"])
    finally:
        report.to_parquet(report_path)


# --- the referee (M9) ------------------------------------------------------------------------


def test_today_shows_the_referees_card_with_the_check_in(run_page):
    text = joined(run_page("today"))
    assert "Referee, Wed 4 Nov" in text
    for words in (
        "Running.",
        "Climbing.",
        "Strength.",
        "Leg exercises: 1 set",
        "Made Tue 3 Nov 20:00",
    ):
        assert words in text, words
    assert "Not medical advice" in text


def test_the_card_waits_for_the_check_in_as_on_the_phone(run_page):
    waiting = joined(run_page("today", "no_check_in_today"))
    assert "Today's card waits for your check-in" in waiting and "Running." not in waiting
    shown = joined(run_page("today", "no_check_in_today", {"show_todays_values_anyway": True}))
    assert "cannot see illness or injury" in shown


def test_without_a_referee_record_today_has_no_card_and_the_page_says_how(run_page):
    assert "Referee" not in joined(run_page("today", "no_referee"))
    app = run_page("referee", "no_referee")
    assert "No referee cards yet" in joined(app) and "coach today" in joined(app)
    assert not app.dataframe


def test_the_referee_page_shows_the_week_the_weeks_and_the_settings(run_page):
    app = run_page("referee")
    text = joined(app)
    assert "This week" in text and "The last 8 weeks" in text and "Settings in use" in text
    week = table_with(app, "Changed a plan")
    assert list(week["Date"]) == ["Mon 2 Nov", "Tue 3 Nov", "Wed 4 Nov", "Thu 5 Nov"]
    weeks = table_with(app, "Days with a card")
    assert weeks['"Easy (HR cap)" runs'].sum() == 1  # the made-up swap
    assert "Wed 4 Nov" in text or "2 Nov (so far)" in set(weeks["Week"])
    settings = table_with(app, "Setting")
    assert "Sat 5 Jun 2027" in set(settings["Value"])
    assert "Not medical advice" in text and "coach referee replay" in text


# --- wording (D47) ---------------------------------------------------------------------------


@pytest.mark.parametrize("scenario", ["full", "no_check_in_today", "data_3_days_old"])
@pytest.mark.parametrize("name", PAGE_NAMES)
def test_no_causal_wording_on_any_page(run_page, name, scenario):
    text = joined(run_page(name, scenario)).replace(FOOTER, "")
    assert CAUSAL.search(text) is None, CAUSAL.search(text)


def test_what_these_mean_passes_the_wording_test_too():
    source = (PAGES_DIR / "recovery.py").read_text(encoding="utf-8")
    assert CAUSAL.search(source.replace("FOOTER", "")) is None


@pytest.mark.parametrize("name", SCORE_PAGES)
def test_the_footer_is_on_every_page_with_scores(run_page, name):
    assert FOOTER in joined(run_page(name))


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_there_is_no_overall_score(run_page, name):
    assert not re.search(
        r"readiness|overall score|recovery score|traffic light", joined(run_page(name)), re.I
    )


def test_body_battery_gets_no_level_on_the_recovery_page(run_page):
    app = run_page("recovery")
    table = table_with(app, "Body Battery")
    for cell in table["Body Battery"]:
        assert "notable" not in cell and "large" not in cell
    assert "a score, no level" in joined(app)


def test_garmins_scores_are_labelled_as_garmins(run_page):
    assert "Garmin's score" in joined(run_page("recovery"))
    assert "Garmin's composite" in joined(run_page("recovery"))
    assert "Garmin's own score" in joined(run_page("today"))


def test_pages_state_which_night_sleep_and_hrv_come_from(run_page):
    assert "from the night before that date's training" in joined(run_page("recovery"))


def test_nutrition_shows_no_single_day_figures(run_page):
    app = run_page("nutrition")
    text = joined(app)
    assert "Trends only, no single-day figures" in text
    assert "at least" in text
    for frame in app.dataframe:
        assert "calories_kcal" not in frame.value.columns


# --- food and recovery, week by week (M10, D71) ---------------------------------------------


def _specs(app: AppTest) -> list[dict]:
    return [json.loads(chart.proto.spec) for chart in app.get("vega_lite_chart")]


def _section_spec(app: AppTest) -> dict:
    (spec,) = [s for s in _specs(app) if "vconcat" in s]
    return spec


def _datasets(app: AppTest) -> dict[str, pd.DataFrame]:
    """Every chart's data by name: Streamlit sends it beside the spec, as Arrow."""
    found = {}
    for chart in app.get("vega_lite_chart"):
        for dataset in chart.proto.datasets:
            found[dataset.name] = pa.ipc.open_stream(dataset.data.data).read_pandas()
    return found


def _rows(app: AppTest, layer: dict) -> pd.DataFrame:
    return _datasets(app)[layer["data"]["name"]]


def test_the_section_shows_the_panels_the_caption_and_the_review(run_page):
    app = run_page("nutrition")
    assert len(app.get("vega_lite_chart")) == 6, "the five panels are one chart"
    text = joined(app)
    assert "Food and recovery, week by week" in text
    assert (
        "Weeks run Monday to Sunday, and a week needs 5 days with a value. Each night's HRV, and "
        "the next day's resting HR, follow that day's food." in text
    )
    for title in nutrition_review.TITLES.values():
        assert title in text
    assert "note version 1" in text and "the only one" in text
    assert [c.value for c in app.caption][-1] == FOOTER, "M7's footer closes the section"
    assert len(_section_spec(app)["vconcat"]) == 5


def test_the_intake_panel_equals_the_bars_above_and_the_tables_equal_the_command(run_page, folders):
    app = run_page("nutrition", state={"food_range": "All"})
    specs = _specs(app)
    bars = next(s for s in specs if "estimated TDEE" in json.dumps(s.get("title", "")))
    above = _rows(app, bars).set_index("start")["average"]
    intake_layer = _section_spec(app)["vconcat"][0]["layer"][0]
    panel = _rows(app, intake_layer).set_index("start")["intake_vs_estimate"]
    assert len(panel) > 40 and set(panel.index) <= set(above.index)
    np.testing.assert_allclose(panel.to_numpy(), above.reindex(panel.index).to_numpy())

    tables = views.load_tables(folders["full"] / "TrainingData" / "processed")
    review = nutrition_review.food_recovery_review(
        tables.get("daily_nutrition"),
        tables.get("recovery_baseline"),
        tables.get("daily_load"),
        tables.get("nutrition_export_changes"),
        42,
    )
    shown = [f.value for f in app.dataframe if "Reads" in f.value.columns]
    assert len(shown) == 3
    for frame, section in zip(shown, review.sections, strict=True):
        pd.testing.assert_frame_equal(
            frame.reset_index(drop=True), nutrition_review.section_table(section)
        )


@pytest.mark.parametrize(("scenario", "missing"), [("no_hrv", "HRV"), ("no_journal", "check-ins")])
def test_a_source_without_values_leaves_its_panel_empty_and_the_caption_says_so(
    run_page, scenario, missing
):
    app = run_page("nutrition", scenario)
    assert len(app.get("vega_lite_chart")) == 6
    (caption,) = [c.value for c in app.caption if c.value.startswith("Weeks run Monday")]
    assert f"No values in these weeks for: {missing}." in caption


def test_a_single_week_still_draws_the_section(run_page):
    app = run_page("nutrition", "single_week")
    assert not app.exception
    week = table_with(app, "Week of")
    assert len(week) == 1 and len(_section_spec(app)["vconcat"]) == 5


def test_sets_per_muscle_explains_the_counting_and_the_age_of_the_export(run_page):
    text = joined(run_page("training"))
    assert "a primary muscle gets 1 per set, a secondary one 0.5" in text
    assert "9 days ago" in text


def test_the_data_page_shows_settings_coverage_and_commands(run_page):
    app = run_page("data")
    text = joined(app)
    assert "HR max" in text and "200 bpm" in text and "42 days" in text
    assert "coach journal sync" in text and "fenix7_pro_solar" in text


# --- privacy and read-only (D44, D45) --------------------------------------------------------


def test_the_command_passes_every_required_setting():
    command = launch.dashboard_command(8123)
    for setting in (
        "--server.address=localhost",
        "--browser.gatherUsageStats=false",
        "--server.showEmailPrompt=false",
        "--client.toolbarMode=viewer",
        "--theme.base=light",
        "--theme.primaryColor=#2a78d6",
        "--server.fileWatcherType=none",
        "--server.port=8123",
    ):
        assert setting in command
    assert command[:4] == [sys.executable, "-m", "streamlit", "run"]
    assert Path(command[4]) == launch.MAIN_SCRIPT and launch.MAIN_SCRIPT.exists()


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("server.address", None),
        ("server.address", ""),
        ("server.address", "0.0.0.0"),
        ("browser.gatherUsageStats", True),
    ],
)
@pytest.mark.parametrize("name", PAGE_NAMES)
def test_an_unsafe_server_gets_the_command_and_no_data(run_page, name, option, value):
    streamlit_config.set_option(option, value)
    app = run_page(name)
    assert not app.exception
    assert "uv run coach dashboard" in [c.value for c in app.code]
    assert app.error and not app.metric and not app.dataframe and not app.get("vega_lite_chart")
    assert not app.title, "stopped before anything else"


def test_the_navigation_is_guarded_too(folders, safe_server, monkeypatch):
    monkeypatch.setenv("COACH_CONFIG", str(folders["full"] / "config.toml"))
    streamlit_config.set_option("browser.gatherUsageStats", True)
    app = AppTest.from_file(str(launch.MAIN_SCRIPT), default_timeout=120).run()
    assert app.error and not app.metric


def test_running_all_pages_changes_nothing_on_disk(run_page, folders):
    processed = folders["full"] / "TrainingData"

    def snapshot():
        return {p: p.read_bytes() for p in processed.rglob("*") if p.is_file()}

    before = snapshot()
    for name in PAGE_NAMES:
        run_page(name)
    assert snapshot() == before


def test_the_app_loads_no_api_client_keyring_or_journal_sync(tmp_path):
    """In a process of its own: running every page must not import them."""
    code = f"""
import sys
from pathlib import Path
from streamlit import config
from streamlit.testing.v1 import AppTest
config.set_option("server.address", "localhost")
config.set_option("browser.gatherUsageStats", False)
for path in sorted(Path(r"{PAGES_DIR}").glob("*.py")):
    app = AppTest.from_file(str(path), default_timeout=120).run()
    assert not app.exception, app.exception
banned = ("httpx", "keyring", "coach.ingest", "coach.journal.sync", "coach.journal.client",
          "coach.pipeline", "coach.cli", "coach.storage.catalog")
print("LOADED:", sorted(m for m in sys.modules if m.startswith(banned)))
"""
    folder = tmp_path / "isolated"
    folder.mkdir()
    env_config = write_config(folder)
    settings = Settings(data_dir=folder / "TrainingData", db_dir=folder / "local")
    write_processed(settings, TODAY)
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env={**os.environ, "COACH_CONFIG": str(env_config)},
        timeout=180,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert "LOADED: []" in result.stdout, result.stdout


def test_no_page_mentions_the_api_key_or_opens_a_file_itself():
    for path in (*PAGES_DIR.glob("*.py"), launch.MAIN_SCRIPT):
        source = path.read_text(encoding="utf-8")
        assert not re.search(r"\b(open|to_parquet|write_text|write_bytes|keyring|httpx)\b", source)


# --- the command -----------------------------------------------------------------------------


def test_coach_dashboard_starts_the_built_command(settings, monkeypatch, capsys):
    monkeypatch.setattr("coach.cli.load_settings", lambda: settings)
    seen = {}

    def fake_run(command, check):
        seen["command"] = command
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr("coach.cli.subprocess.run", fake_run)
    assert cli_main(["dashboard", "--port", "8555"]) == 0
    assert seen["command"] == launch.dashboard_command(8555)
    assert "localhost:8555" in capsys.readouterr().out


def test_ctrl_c_stops_it_cleanly(settings, monkeypatch):
    monkeypatch.setattr("coach.cli.load_settings", lambda: settings)

    def interrupted(command, check):
        raise KeyboardInterrupt

    monkeypatch.setattr("coach.cli.subprocess.run", interrupted)
    assert cli_main(["dashboard"]) == 0


def test_coach_dashboard_without_a_config_says_so(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("COACH_CONFIG", str(tmp_path / "absent.toml"))
    assert cli_main(["dashboard"]) == 1
    assert "coach init" in capsys.readouterr().err
