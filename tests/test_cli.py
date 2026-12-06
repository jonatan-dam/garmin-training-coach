"""CLI flows against the fake API, including checks that secrets never reach files or output."""

import io
from datetime import date, datetime

import pandas as pd
import pytest

from coach import cli
from coach.ingest.garmin_api.auth import store_api_key
from tests.conftest import FAKE_API_KEY, FAKE_TOKEN, FakeGarmin, activity
from tests.dashboard_data import write_processed


def test_nutrition_review_command(settings, monkeypatch, capsys):
    """M10 (D69): the fixed questions, read-only, on made-up tables."""
    write_processed(settings, pd.Timestamp("2026-11-04"), referee=False)
    monkeypatch.setattr("coach.cli.load_settings", lambda: settings)
    assert cli.main(["nutrition", "review"]) == 0
    out = capsys.readouterr().out
    assert "note version 1" in out and "E1  " in out and "E3  " in out
    assert cli.main(["nutrition", "review", "--from", "2026-06-01", "--to", "2026-08-31"]) == 0
    assert "Food and recovery, 1 Jun 2026 .. 31 Aug 2026" in capsys.readouterr().out
    assert cli.main(["nutrition", "review", "--from", "2026-09-01", "--to", "2026-08-31"]) == 1
    assert "is after --to" in capsys.readouterr().err


def test_nutrition_review_without_a_food_log_says_how_to_import_it(settings, monkeypatch, capsys):
    write_processed(settings, pd.Timestamp("2026-11-04"), macrofactor=False, referee=False)
    monkeypatch.setattr("coach.cli.load_settings", lambda: settings)
    assert cli.main(["nutrition", "review"]) == 0
    assert "No food log imported" in capsys.readouterr().out


def _processed_bytes(settings) -> dict:
    return {p.name: p.read_bytes() for p in settings.processed_dir.rglob("*") if p.is_file()}


def test_model_compare_command_is_read_only(settings, monkeypatch, capsys):
    """M11 (D78, D84): both targets by default, one with --target; processed/ is unchanged, and
    the only write is the evaluation record (M11's note, version 2), backed up."""
    write_processed(settings, pd.Timestamp("2026-11-04"), referee=False)
    monkeypatch.setattr("coach.cli.load_settings", lambda: settings)
    before = _processed_bytes(settings)
    assert cli.main(["model", "compare"]) == 0
    out = capsys.readouterr().out
    assert "note version 2" in out.splitlines()[0]
    assert settings.evaluation_db_path.exists()
    assert (settings.backup_dir / "evaluation.sqlite").exists()
    assert "T1  Morning recovery rating" in out and "T2  HRV score" in out
    assert "too few: 21 check-ins; 28 are needed before the first test week" in out
    assert "T2 history (a lead, not a test): test weeks" in out
    assert cli.main(["model", "compare", "--target", "hrv"]) == 0
    hrv_only = capsys.readouterr().out
    assert "T1  " not in hrv_only and "T2  HRV score" in hrv_only
    assert _processed_bytes(settings) == before
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["model", "compare", "--target", "sleep"])
    capsys.readouterr()


def test_model_compare_without_macrofactor_or_m10_tables(settings, monkeypatch, capsys):
    write_processed(settings, pd.Timestamp("2026-11-04"), macrofactor=False, referee=False)
    monkeypatch.setattr("coach.cli.load_settings", lambda: settings)
    assert cli.main(["model", "compare", "--target", "hrv"]) == 0
    out = capsys.readouterr().out
    assert "skipped: the food log is not imported" in out and "Weight: no weigh-ins." in out

    write_processed(settings, pd.Timestamp("2026-11-04"), referee=False)
    for name in ("nutrition_features.parquet", "weight_features.parquet"):
        (settings.processed_dir / name).unlink()
    assert cli.main(["model", "compare", "--target", "hrv"]) == 0
    out = capsys.readouterr().out
    assert "skipped: run `coach rebuild` to build the food and weight features" in out


def test_model_compare_without_check_ins_still_runs_t2(settings, monkeypatch, capsys):
    write_processed(settings, pd.Timestamp("2026-11-04"), journal=False, referee=False)
    monkeypatch.setattr("coach.cli.load_settings", lambda: settings)
    assert cli.main(["model", "compare"]) == 0
    out = capsys.readouterr().out
    assert "too few: 0 check-ins; 28 are needed before the first test week" in out
    assert "T2 history (a lead, not a test): test weeks" in out


def test_model_compare_prints_plain_ascii_where_the_output_is_not_utf8(settings, monkeypatch):
    """Piped output on Windows is cp1252, which lacks "−" (U+2212) and is read back as UTF-8 or
    the OEM code page: the footer's "−" and "÷" print as "-" and "/"."""
    write_processed(settings, pd.Timestamp("2026-11-04"), referee=False)
    monkeypatch.setattr("coach.cli.load_settings", lambda: settings)
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252", newline="")
    monkeypatch.setattr("sys.stdout", stream)
    assert cli.main(["model", "compare", "--target", "hrv"]) == 0
    stream.flush()
    out = raw.getvalue().decode("ascii")
    assert "less error = 1 - the first's error / the second's." in out
    assert "T2 history (a lead, not a test): test weeks" in out
    assert cli._printable("1 − 2 ÷ 3 → 4 × 5", stream) == "1 - 2 / 3 ? 4 ? 5"
    for utf8 in (io.StringIO(), io.TextIOWrapper(io.BytesIO(), encoding="UTF8")):
        assert cli._printable("1 − 2 ÷ 3", utf8) == "1 − 2 ÷ 3"  # kept as written


def test_model_compare_says_to_run_again_when_a_table_is_being_rewritten(
    settings, monkeypatch, capsys
):
    write_processed(settings, pd.Timestamp("2026-11-04"), referee=False)
    monkeypatch.setattr("coach.cli.load_settings", lambda: settings)
    (settings.processed_dir / "daily_load.parquet").write_bytes(b"half-written")
    assert cli.main(["model", "compare"]) == 1  # read twice, 0.2 s apart, then given up
    assert "daily_load could not be read" in capsys.readouterr().err


def test_recovery_days_must_be_positive(capsys):
    assert cli.build_parser().parse_args(["recovery", "--days", "3"]).days == 3
    assert cli.build_parser().parse_args(["recovery"]).days == 7
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["recovery", "--days", "0"])
    capsys.readouterr()


@pytest.fixture
def configured(tmp_path, monkeypatch, memory_keyring, settings):
    config = tmp_path / "config.toml"
    config.write_text(f"data_dir = '{settings.data_dir}'\ndb_dir = '{settings.db_dir}'\n")
    monkeypatch.setenv("COACH_CONFIG", str(config))
    store_api_key(FAKE_API_KEY)
    fake = FakeGarmin()
    fake.fill(date(2026, 10, 1), date(2026, 10, 7))
    fake.activities = [activity(1, datetime(2026, 10, 2, 6))]
    monkeypatch.setattr(cli, "_http", fake.http)
    monkeypatch.setattr(cli.GarminClient, "__init__", _no_pacing(cli.GarminClient.__init__))
    return settings


def _no_pacing(init):
    def wrapped(self, http, token, **kwargs):
        init(self, http, token, min_interval_s=0, sleep=lambda _s: None)

    return wrapped


def test_fetch_then_summary(configured, capsys):
    assert cli.main(["fetch", "--from", "2026-10-01", "--to", "2026-10-07"]) == 0
    assert cli.main(["summary"]) == 0
    out = capsys.readouterr().out
    assert "daily_wellness: 7 days" in out
    assert "activities: 1" in out
    assert (configured.backup_dir / "catalog.sqlite").exists()


def test_secrets_never_written_to_files_or_output(configured, capsys):
    cli.main(["auth", "check"])
    cli.main(["fetch", "--from", "2026-10-01", "--to", "2026-10-07"])
    cli.main(["probe", "--years", "1"])
    captured = capsys.readouterr()
    for secret in (FAKE_API_KEY, FAKE_TOKEN):
        assert secret not in captured.out + captured.err
        for root in (configured.data_dir, configured.db_dir):
            for path in root.rglob("*"):
                if path.is_file():
                    assert secret.encode() not in path.read_bytes(), path


def test_probe_reports_history_depth(configured, capsys):
    assert cli.main(["probe", "--years", "1"]) == 0
    out = capsys.readouterr().out
    assert "earliest activity (local start): 2026-10-02 07:00:00" in out


def test_missing_key_is_a_clean_error(configured, memory_keyring, capsys):
    memory_keyring.passwords.clear()
    assert cli.main(["auth", "check"]) == 1
    assert "coach auth set-key" in capsys.readouterr().err


def test_fetch_gets_details_and_files_then_import_fit_from_inbox(configured, capsys):
    from tests.conftest import fit_file

    assert cli.main(["fetch", "--from", "2026-10-01", "--to", "2026-10-07"]) == 0
    assert "Activity details and files: 3 requests" in capsys.readouterr().out
    configured.inbox_dir.mkdir(parents=True, exist_ok=True)
    (configured.inbox_dir / "run.fit").write_bytes(fit_file(datetime(2026, 10, 2, 6)))
    (configured.inbox_dir / "junk.fit").write_bytes(b"junk")
    assert cli.main(["import-fit"]) == 0
    captured = capsys.readouterr()
    assert "Imported 1 file(s)" in captured.out and "1 FIT files" in captured.out
    assert "junk.fit" in captured.err


def test_backfill_then_summary_shows_coverage_per_year(configured, capsys):
    assert cli.main(["backfill", "--from", "2026-10-01", "--to", "2026-10-07"]) == 0
    out = capsys.readouterr().out
    assert "2026-10: " in out and "Range complete." in out
    assert cli.main(["summary"]) == 0
    assert "coverage per year" in capsys.readouterr().out


def test_backfill_stops_at_budget_and_says_how_to_resume(configured, capsys):
    args = ["backfill", "--from", "2026-09-01", "--to", "2026-10-07", "--max-requests", "3"]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "Stopped at 2026-10: request budget of 3 used up" in out
    assert "Run the same command again to resume." in out
    assert (configured.backup_dir / "catalog.sqlite").exists()
