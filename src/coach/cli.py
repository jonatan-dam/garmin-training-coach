"""Command-line entry point: `uv run coach <command>`."""

from __future__ import annotations

import argparse
import codecs
import getpass
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import asdict
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx

from coach.app.launch import DEFAULT_PORT, dashboard_command
from coach.config import (
    ConfigError,
    Settings,
    default_config_path,
    load_settings,
    write_default_config,
)
from coach.ingest.fit_files.importer import import_files
from coach.ingest.garmin_api.auth import AuthError, exchange_token, load_api_key, store_api_key
from coach.ingest.garmin_api.backfill import backfill
from coach.ingest.garmin_api.client import GarminApiError, GarminClient
from coach.ingest.garmin_api.endpoints import ACTIVITY_DETAILS, ACTIVITY_ENDPOINTS, ACTIVITY_FILE
from coach.ingest.garmin_api.fetch import Fetcher, utc_now_iso
from coach.ingest.garmin_api.probe import probe_history
from coach.ingest.macrofactor.importer import import_exports
from coach.journal.client import (
    JournalClient,
    JournalError,
    load_service_token,
    store_service_token,
)
from coach.journal.store import JournalStore
from coach.journal.sync import sync as sync_journal
from coach.phone import schedule
from coach.phone.snapshot import SnapshotError
from coach.phone.update import (
    DEFAULT_DAYS,
    OK,
    Services,
    last_run,
    publish_only,
    run_text,
    run_update,
)
from coach.pipeline import (
    export_referee,
    nutrition_review_report,
    rebuild,
    rebuild_features,
    rebuild_journal,
    rebuild_message,
    recovery_report,
    summarize,
    update_exercise_list,
)
from coach.recommend import reports
from coach.recommend.card import card_text
from coach.recommend.referee import (
    make_card,
    record_phone_picks,
    settings_changed,
    show_in_cli,
)
from coach.recommend.settings import RefereeSettingsError, parse_set, with_changes
from coach.recommend.store import PHASES, RefereeStore
from coach.storage.catalog import Catalog
from coach.storage.raw_store import RawStore
from coach.strength import commands as strength_commands
from coach.strength.settings import StrengthSettingsError
from coach.transform.build import build_activities

HTTP_TIMEOUT_S = 60.0
# Rate limits are undocumented: start small, raise once runs show no 429s (roadmap M4).
DEFAULT_BACKFILL_BUDGET = 500


def _http() -> httpx.Client:
    return httpx.Client(timeout=HTTP_TIMEOUT_S)


def _fetcher(settings: Settings, http: httpx.Client, catalog: Catalog) -> Fetcher:
    token = exchange_token(http, load_api_key())
    return Fetcher(GarminClient(http, token), RawStore(settings.raw_dir), catalog)


def _backup(settings: Settings, catalog: Catalog) -> None:
    catalog.backup_to(settings.backup_dir / settings.catalog_path.name)


def cmd_init(_args) -> int:
    path = write_default_config()
    settings = load_settings(path)
    for directory in (
        settings.raw_dir,
        settings.processed_dir,
        settings.inbox_dir,
        settings.db_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)
    print(f"Config:    {path}")
    print(f"Data dir:  {settings.data_dir}")
    print(f"Databases: {settings.db_dir}")
    return 0


def cmd_auth_set_key(_args) -> int:
    api_key = getpass.getpass("Garmin Personal API key (input hidden): ")
    store_api_key(api_key)
    print("API key stored in Windows Credential Manager.")
    return 0


def cmd_auth_check(_args) -> int:
    with _http() as http:
        token = exchange_token(http, load_api_key())
    print(
        f"OK: access token obtained ({token.format} format), "
        f"valid until {token.expires_at:%Y-%m-%d %H:%M} UTC."
    )
    return 0


def cmd_fetch(args) -> int:
    settings = load_settings()
    start, end = args.from_date, args.to_date
    with _http() as http, Catalog(settings.catalog_path) as catalog:
        fetcher = _fetcher(settings, http, catalog)
        stats = fetcher.fetch_range(start, end)
        # Details and files for every known activity not fetched yet (each only once).
        known = build_activities(fetcher.store, catalog)["activity_id"]
        per_activity = fetcher.fetch_activities(int(i) for i in known)
        result = rebuild(settings, catalog)
        _backup(settings, catalog)
    print(f"Fetched {start} .. {end}: {stats.requests} requests, {stats.new_objects} new objects.")
    print(
        f"Activity details and files: {per_activity.requests} requests, "
        f"{per_activity.new_objects} new objects."
    )
    print(rebuild_message(result) + " Run `coach summary` for details.")
    return 0


def cmd_backfill(args) -> int:
    settings = load_settings()
    endpoints = ACTIVITY_ENDPOINTS if args.workouts else (ACTIVITY_DETAILS, ACTIVITY_FILE)
    with _http() as http, Catalog(settings.catalog_path) as catalog:
        fetcher = _fetcher(settings, http, catalog)
        fetcher.budget = args.max_requests
        print(f"Backfill {args.from_date} .. {args.to_date}, newest month first.")
        result = backfill(fetcher, args.from_date, args.to_date, endpoints, progress=print)
        rebuilt = rebuild(settings, catalog)
        _backup(settings, catalog)
    print(f"{result.requests} requests in {len(result.batches)} complete month(s).")
    if result.stopped:
        print(f"Stopped at {result.stopped}. Run the same command again to resume.")
    else:
        print("Range complete.")
    print(rebuild_message(rebuilt) + " Run `coach summary` for coverage per year.")
    return 0


def cmd_import_fit(args) -> int:
    settings = load_settings()
    paths = args.paths or [settings.inbox_dir]
    with Catalog(settings.catalog_path) as catalog:
        stats = import_files(paths, RawStore(settings.raw_dir), catalog, utc_now_iso)
        result = rebuild(settings, catalog)
        _backup(settings, catalog)
    print(
        f"Imported {len(stats.imported)} file(s); {len(stats.already_imported)} already imported."
    )
    if stats.rejected:
        print(f"Skipped (not a FIT activity file): {', '.join(stats.rejected)}", file=sys.stderr)
    print(rebuild_message(result))
    return 0


def cmd_import_macrofactor(args) -> int:
    settings = load_settings()
    paths = args.paths or [settings.inbox_dir]
    with Catalog(settings.catalog_path) as catalog:
        stats = import_exports(paths, RawStore(settings.raw_dir), catalog, utc_now_iso)
        result = rebuild(settings, catalog)
        _backup(settings, catalog)
    print(
        f"Imported {len(stats.imported)} file(s); {len(stats.already_imported)} already imported."
    )
    for warning in stats.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    if stats.rejected:
        print(f"Skipped (not a MacroFactor export): {', '.join(stats.rejected)}", file=sys.stderr)
    print(rebuild_message(result) + " Run `coach summary` for details.")
    return 0


def cmd_probe(args) -> int:
    settings = load_settings()
    with _http() as http, Catalog(settings.catalog_path) as catalog:
        result = probe_history(_fetcher(settings, http, catalog), date.today(), args.years)
        rebuild(settings, catalog)
        _backup(settings, catalog)
    for endpoint, days in result.days_with_data.items():
        earliest = min(days).isoformat() if days else "none found"
        print(f"{endpoint:16} earliest probed day with data: {earliest}")
        missing = [d.isoformat() for d in result.days_without_data[endpoint]]
        print(f"{'':16} probed days without data: {', '.join(missing) or '-'}")
    print(
        f"{'activities':16} earliest activity (local start): "
        f"{result.earliest_activity_local or 'none found'}"
    )
    return 0


def cmd_rebuild(_args) -> int:
    settings = load_settings()
    with Catalog(settings.catalog_path) as catalog:
        result = rebuild(settings, catalog)
    print(rebuild_message(result))
    journal = rebuild_journal(settings)
    if journal is not None:
        print(f"Journal: {len(journal[0])} morning entries, {len(journal[1])} session entries.")
    return 0


def cmd_journal_set_token(_args) -> int:
    client_id = input("Cloudflare Access service token Client ID: ")
    client_secret = getpass.getpass("Client Secret (input hidden): ")
    store_service_token(client_id, client_secret)
    print("Service token stored in Windows Credential Manager.")
    return 0


def cmd_journal_sync(_args) -> int:
    settings = load_settings()
    if not settings.journal_url:
        raise ConfigError(
            f"No journal_url in {default_config_path()}. Add the app's address, e.g. "
            "journal_url = 'https://coach-journal.<subdomain>.workers.dev'."
        )
    token = load_service_token()
    with (
        _http() as http,
        Catalog(settings.catalog_path) as catalog,
        JournalStore(settings.journal_db_path) as journal,
    ):
        client = JournalClient(http, settings.journal_url, token)
        stats = sync_journal(client, RawStore(settings.raw_dir), catalog, journal)
        journal.backup_to(settings.backup_dir / settings.journal_db_path.name)
        _backup(settings, catalog)
    morning, sessions = rebuild_journal(settings)
    rebuild_features(settings)  # session RPE and injury flags come from the journal
    print(f"Synced: {stats.received} changes in {stats.pages} page(s), {stats.changed} applied.")
    print(f"Journal: {len(morning)} morning entries, {len(sessions)} session entries.")
    if stats.invalid:
        print(
            f"Warning: {len(stats.invalid)} entries fail local validation (questions.json may "
            f"differ from the deployed app): {', '.join(stats.invalid)}",
            file=sys.stderr,
        )
    return 0


def cmd_summary(_args) -> int:
    print(summarize(load_settings()))
    return 0


def cmd_recovery(args) -> int:
    print(recovery_report(load_settings(), args.days))
    return 0


def cmd_nutrition_review(args) -> int:
    """Food and recovery seen together (M10, D69): read-only, from the processed tables."""
    if args.from_date and args.to_date and args.from_date > args.to_date:
        raise ConfigError(f"--from {args.from_date} is after --to {args.to_date}.")
    print(nutrition_review_report(load_settings(), args.from_date, args.to_date))
    return 0


def _evaluation_store(settings: Settings):
    """The evaluation record (M12, D84), backed up to OneDrive after each write."""
    from coach.evaluate.frozen import EvaluationStore

    return EvaluationStore(
        settings.evaluation_db_path, settings.backup_dir / settings.evaluation_db_path.name
    )


def cmd_model_compare(args) -> int:
    """The model comparison (M11, D78; note version 2, D84): from the processed tables, terminal
    only. It writes only to the evaluation record: finished stretches, the first time shown."""
    from coach.analysis import views
    from coach.evaluate.compare import model_report, render_report  # loads scikit-learn
    from coach.models.inputs import MODEL_TABLE_FILES

    settings = load_settings()
    tables = views.load_tables(settings.processed_dir, files=MODEL_TABLE_FILES)
    if tables.busy:
        names = ", ".join(tables.busy)
        raise ConfigError(f"{names} could not be read (a rebuild is writing it): run it again.")
    keys = ("rating", "hrv") if args.target is None else (args.target,)
    now = _now()
    with _evaluation_store(settings) as store:
        report = model_report(tables, now.date(), keys, store, now.isoformat(timespec="seconds"))
    print(_printable(render_report(report), sys.stdout), end="")
    return 0


_ASCII = str.maketrans({"−": "-", "÷": "/"})


def _printable(text: str, stream) -> str:
    """`text` as `stream` can show it. A console and UTF-8 output take it as written. Other output
    (piped on Windows: cp1252, read back as UTF-8 by one reader and the OEM code page by another)
    gets plain ASCII, which every reader decodes alike: the note's footer has "−" and "÷", which
    become "-" and "/", and anything else outside ASCII becomes "?"."""
    try:
        utf8 = codecs.lookup(getattr(stream, "encoding", None) or "utf-8").name == "utf-8"
    except LookupError:
        utf8 = False
    if utf8:
        return text
    return text.translate(_ASCII).encode("ascii", errors="replace").decode("ascii")


def cmd_exercises(_args) -> int:
    settings = load_settings()
    path = settings.exercise_regions_path
    try:
        with Catalog(settings.catalog_path) as catalog:
            result = update_exercise_list(settings, catalog)
    except PermissionError:
        print(f"Error: cannot write {path}. Close it in Excel and try again.", file=sys.stderr)
        return 1
    if result is None:
        print("No MacroFactor workout log yet. Run `coach import-macrofactor`.", file=sys.stderr)
        return 1
    rebuild_features(settings)
    print(f"Exercise list: {path}")
    print(
        f"  {result.total} lifts: {result.placed} placed from MacroFactor's muscles, "
        f"{result.from_name} from their names, {result.unplaced} not placed; "
        f"{result.reviewed} reviewed."
    )
    print(
        f"  Please check: rows with basis `name` or no region, and the {result.calisthenics} "
        "marked calisthenics. Set reviewed to yes on what you have checked; those rows are "
        "never overwritten."
    )
    print("  Load tables rebuilt. After editing the list, run `coach rebuild`.")
    return 0


def cmd_dashboard(args) -> int:
    settings = load_settings()  # a clear error now, not a blank page later
    command = dashboard_command(args.port)
    print(f"Dashboard on http://localhost:{args.port} (this PC only). Ctrl+C stops it.")
    print(f"Data folder: {settings.processed_dir}", flush=True)
    try:
        return subprocess.run(command, check=False).returncode
    except KeyboardInterrupt:
        return 0


def cmd_update(args) -> int:
    settings = load_settings()
    with _http() as http:
        run = run_update(
            settings,
            Services(http),
            days=args.days,
            trigger="schedule" if args.scheduled else "hand",
            wait=args.scheduled,
        )
    print(run_text(asdict(run)))  # a no-op under pythonw.exe, which has no console
    print(f"Log: {settings.update_log_path}")
    return 1 if run.failed else 0


def cmd_publish(_args) -> int:
    settings = load_settings()
    with _http() as http:
        step = publish_only(settings, Services(http))
    print(f"publish: {step.status}. {step.detail}")
    return 0 if step.status == OK else 1


def cmd_schedule_install(_args) -> int:
    settings = load_settings()
    spec = schedule.install(settings)
    print(
        f"Installed the Windows task {schedule.TASK_NAME}: `coach update` "
        f"{spec.delay_minutes} min after you sign in, then every {spec.interval_minutes} min "
        "while you stay signed in. It runs only while you are logged on and never wakes the PC."
    )
    print("Remove it with `uv run coach schedule remove`.")
    print(schedule.status_text(schedule.query()))
    return 0


def cmd_schedule_remove(_args) -> int:
    if schedule.remove():
        print(f"Removed the Windows task {schedule.TASK_NAME}.")
    else:
        print(f"No Windows task {schedule.TASK_NAME} to remove.")
    return 0


def cmd_schedule_status(_args) -> int:
    settings = load_settings()
    print(schedule.status_text(schedule.query()))
    record = last_run(settings.update_log_path)
    print("Last `coach update`:" if record else "No `coach update` run logged yet.")
    if record:
        print(run_text(record))
    return 0


def _now() -> datetime:
    return datetime.now().astimezone()


def _referee_tables(settings: Settings):
    from coach.analysis import views

    tables = views.load_tables(settings.processed_dir)
    if tables.nothing_built:
        raise ConfigError("No processed data yet. Run `coach fetch` or `coach rebuild` first.")
    if tables.busy:
        raise ConfigError("A rebuild is replacing tables right now. Try again in a moment.")
    return tables


def _referee_backup(settings: Settings, store: RefereeStore) -> None:
    store.backup_to(settings.backup_dir / settings.referee_db_path.name)


def cmd_today(args) -> int:
    """The referee's card (M9): made, stored in the record and shown with the synced check-in."""
    settings = load_settings()
    tables = _referee_tables(settings)
    now = _now()
    day = args.date or now.date()
    planner = None
    if settings.strength.mode == "live":
        # From the switch the card's strength line is the planner's (rules version 3, D106):
        # the same plan `coach update` makes and stores.
        from coach.strength.service import plan_for_update

        _made, planner = plan_for_update(settings, tables, now)
    with RefereeStore(settings.referee_db_path) as store:
        record_phone_picks(store, tables, now)
        card, _new = make_card(store, tables, day, now, settings.referee.settings, planner)
        resolved = show_in_cli(store, card, tables, now)
        changed_settings = settings_changed(store, card)
        _referee_backup(settings, store)
    export_referee(settings)
    title = "Today" if day == now.date() else "Card for"
    print(card_text(resolved, f"{title}, {day:%a} {day.day} {day:%b}"))
    if not resolved["check_in"]:
        print(
            "\nNo check-in synced for this day. Checked in on the phone? Run `coach journal sync`."
        )
    if changed_settings:
        print(
            "\nThe referee's settings differ from the last card's. Record why with "
            '`coach referee note "..."`, so a later review can tell the periods apart.'
        )
    return 0


def cmd_phase(args) -> int:
    """Record Garmin's phase as the watch shows it (M9, D59)."""
    settings = load_settings()
    now = _now()
    effective = args.date or now.date()
    with RefereeStore(settings.referee_db_path) as store:
        store.add_phase(args.phase, effective, now.isoformat(timespec="seconds"))
        _referee_backup(settings, store)
    print(
        f"Recorded Garmin's phase: {args.phase} from {effective:%a} {effective.day} "
        f"{effective:%b}. A review is due at each phase change: `coach referee review`."
    )
    return 0


def cmd_referee(args) -> int:
    settings = load_settings()
    if not settings.referee_db_path.exists():
        print("No referee cards yet. `coach today` makes one.")
        return 0
    tables = _referee_tables(settings)
    with RefereeStore(settings.referee_db_path) as store:
        text = reports.history_text(
            store, tables, settings.referee.settings, args.history, _now().date()
        )
    print(text)
    return 0


def _journal_tables(settings: Settings):
    """Only the check-ins (M12's next-day answers): none yet is fine, a rewrite in progress not."""
    from coach.analysis import views

    tables = views.load_tables(
        settings.processed_dir, files={"journal_morning": views.TABLE_FILES["journal_morning"]}
    )
    if tables.busy:
        raise ConfigError("A rebuild is replacing tables right now. Try again in a moment.")
    return tables


def cmd_referee_replay(args) -> int:
    settings = load_settings()
    changes = dict(parse_set(text) for text in args.set or [])
    with_changes(settings.referee.settings, changes)  # a bad value is an error before replaying
    if not settings.referee_db_path.exists():
        print("No referee cards yet. `coach today` makes one.")
        return 0
    tables = _journal_tables(settings)
    with RefereeStore(settings.referee_db_path) as store:
        print(reports.replay_text(store, changes, args.weeks, _now().date(), tables))
    return 0


def cmd_referee_evaluate(_args) -> int:
    """The cards against the next-day answers (M12, D82-D86): terminal only. It reads the record
    and the processed tables and writes only to the evaluation record."""
    from coach.analysis import views
    from coach.evaluate.referee import referee_evaluation, render_report

    settings = load_settings()
    tables = views.load_tables(settings.processed_dir)
    if tables.busy:
        raise ConfigError("A rebuild is replacing tables right now. Try again in a moment.")
    records, notes = {}, []
    if settings.referee_db_path.exists():
        with RefereeStore(settings.referee_db_path) as store:
            records, notes = store.of_record(), store.notes()
    now = _now()
    with _evaluation_store(settings) as evaluation:
        report = referee_evaluation(
            records, notes, tables, now.date(), evaluation, now.isoformat(timespec="seconds")
        )
    print(_printable(render_report(report), sys.stdout), end="")
    return 0


def cmd_referee_review(args) -> int:
    settings = load_settings()
    if not settings.referee_db_path.exists():
        print("No referee cards yet. `coach today` makes one.")
        return 0
    tables = _referee_tables(settings)
    now = _now()
    end = args.to_date or now.date() - timedelta(days=1)
    with RefereeStore(settings.referee_db_path) as store:
        start = args.from_date
        if start is None:
            reviews = store.reviews()
            first = min((c.card_date for c in store.cards()), default=end.isoformat())
            start = (
                date.fromisoformat(reviews[-1]["period_to"]) + timedelta(days=1)
                if reviews
                else date.fromisoformat(first)
            )
        if start > end:
            print(f"Nothing to review: the period would start {start} and end {end}.")
            return 0
        print(reports.review_text(store, tables, settings.referee.settings, start, end))
        store.add_review(now.isoformat(timespec="seconds"), start, end)
        _referee_backup(settings, store)
    print(f"\nRecorded as a review of {start} .. {end}.")
    return 0


def cmd_referee_note(args) -> int:
    settings = load_settings()
    text = " ".join(args.text).strip()
    if not text:
        raise ConfigError('Write a short note, e.g. `coach referee note "taper steps 2 to 1"`.')
    with RefereeStore(settings.referee_db_path) as store:
        store.add_note(
            _now().isoformat(timespec="seconds"), text[:500], settings.referee.settings.as_dict()
        )
        _referee_backup(settings, store)
    print("Noted, with today's date and the current referee settings.")
    return 0


def _date(value: str) -> date:
    return date.fromisoformat(value)


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="coach", description="Personal Garmin training coach")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help=f"create config ({default_config_path()}) and data folders")

    auth = sub.add_parser("auth", help="manage the Garmin API key").add_subparsers(
        dest="auth_command", required=True
    )
    auth.add_parser("set-key", help="store the API key in Windows Credential Manager")
    auth.add_parser("check", help="exchange the key for an access token")

    fetch = sub.add_parser(
        "fetch", help="fetch wellness data and activities (with details and files) for a range"
    )
    fetch.add_argument(
        "--from",
        dest="from_date",
        type=_date,
        default=date.today() - timedelta(days=29),
        help="YYYY-MM-DD",
    )
    fetch.add_argument("--to", dest="to_date", type=_date, default=date.today(), help="YYYY-MM-DD")

    backfill_cmd = sub.add_parser(
        "backfill",
        help="fetch a long history month by month, newest first; resumable",
    )
    backfill_cmd.add_argument(
        "--from", dest="from_date", type=_date, required=True, help="YYYY-MM-DD"
    )
    backfill_cmd.add_argument(
        "--to", dest="to_date", type=_date, default=date.today(), help="YYYY-MM-DD"
    )
    backfill_cmd.add_argument(
        "--max-requests",
        type=int,
        default=DEFAULT_BACKFILL_BUDGET,
        help=f"stop after this many requests (default {DEFAULT_BACKFILL_BUDGET})",
    )
    backfill_cmd.add_argument(
        "--no-workouts",
        dest="workouts",
        action="store_false",
        help="skip the per-activity workouts endpoint (saves one request per activity)",
    )

    probe = sub.add_parser("probe", help="check how far back each data type goes")
    probe.add_argument("--years", type=int, default=12)

    import_fit = sub.add_parser("import-fit", help="import local .fit / .zip activity files")
    import_fit.add_argument(
        "paths", nargs="*", type=Path, help="files or folders (default: the inbox folder)"
    )

    import_mf = sub.add_parser(
        "import-macrofactor",
        help="import MacroFactor exports (food log .xlsx, workouts .csv)",
    )
    import_mf.add_argument(
        "paths", nargs="*", type=Path, help="files or folders (default: the inbox folder)"
    )

    sub.add_parser("rebuild", help="rebuild processed tables from raw data")
    sub.add_parser("summary", help="show coverage and validation results")
    recovery = sub.add_parser("recovery", help="show recent recovery scores against your usual")
    recovery.add_argument("--days", type=_positive_int, default=7, help="days to show (default 7)")
    nutrition = sub.add_parser(
        "nutrition", help="food and recovery seen together, for review (M10)"
    ).add_subparsers(dest="nutrition_command", required=True)
    nutrition_review = nutrition.add_parser(
        "review",
        help="the fixed questions of docs/preregistration/m10.md, on the whole food log",
    )
    nutrition_review.add_argument(
        "--from", dest="from_date", type=_date, default=None, help="first food date, YYYY-MM-DD"
    )
    nutrition_review.add_argument(
        "--to", dest="to_date", type=_date, default=None, help="last food date, YYYY-MM-DD"
    )
    model = sub.add_parser(
        "model", help="models against naive references, walk-forward by week (M11)"
    ).add_subparsers(dest="model_command", required=True)
    model_compare = model.add_parser(
        "compare",
        help="the comparisons fixed in docs/preregistration/m11.md, read-only",
    )
    model_compare.add_argument(
        "--target",
        choices=("rating", "hrv"),
        default=None,
        help="the morning rating (T1) or the HRV score (T2); default both",
    )
    sub.add_parser(
        "exercises",
        help="create or refresh exercise_regions.csv: each lift's body region and calisthenics",
    )
    dashboard = sub.add_parser("dashboard", help="open the local dashboard in the browser")
    dashboard.add_argument(
        "--port", type=_positive_int, default=DEFAULT_PORT, help=f"default {DEFAULT_PORT}"
    )

    journal = sub.add_parser("journal", help="phone journal").add_subparsers(
        dest="journal_command", required=True
    )
    journal.add_parser("set-token", help="store the Access service token in Credential Manager")
    journal.add_parser("sync", help="pull new journal entries from the phone app")

    update = sub.add_parser(
        "update", help="fetch recent days, sync the journal, rebuild, publish the phone snapshot"
    )
    update.add_argument(
        "--days",
        type=_positive_int,
        default=DEFAULT_DAYS,
        help=f"days to fetch, ending today (default {DEFAULT_DAYS})",
    )
    update.add_argument(
        "--scheduled", action="store_true", help=argparse.SUPPRESS
    )  # set by the Windows task: wait for the network first
    sub.add_parser("publish", help="send the phone snapshot from the tables as they are")

    schedule_cmd = sub.add_parser(
        "schedule", help="run `coach update` after sign-in and hourly while signed in"
    ).add_subparsers(dest="schedule_command", required=True)
    schedule_cmd.add_parser("install", help="register the Windows task (or replace it)")
    schedule_cmd.add_parser("remove", help="unregister the Windows task")
    schedule_cmd.add_parser("status", help="the task's last and next runs, and the last update")

    today = sub.add_parser(
        "today", help="the referee's card: Garmin's running and MacroFactor's lifting together"
    )
    today.add_argument("--date", type=_date, default=None, help="YYYY-MM-DD (default today)")

    phase = sub.add_parser("phase", help="record Garmin's phase when the watch shows a new one")
    phase.add_argument("phase", choices=PHASES)
    phase.add_argument("--date", type=_date, default=None, help="from YYYY-MM-DD (default today)")

    referee = sub.add_parser(
        "referee", help="the referee's past weeks; replay, review and notes on settings"
    )
    referee.add_argument(
        "--history",
        type=_positive_int,
        nargs="?",
        const=8,
        default=8,
        metavar="N",
        help="weeks to list (default 8)",
    )
    referee_sub = referee.add_subparsers(dest="referee_command")
    replay = referee_sub.add_parser(
        "replay", help="recompute past cards with other settings and list the days that differ"
    )
    replay.add_argument(
        "--set", action="append", metavar="NAME=VALUE", help="a setting to try (repeatable)"
    )
    replay.add_argument(
        "--weeks", type=_positive_int, default=4, help="weeks back to replay (default 4)"
    )
    review = referee_sub.add_parser(
        "review", help="describe a period: causes, steps, swaps, answers and trends"
    )
    review.add_argument("--from", dest="from_date", type=_date, default=None, help="YYYY-MM-DD")
    review.add_argument("--to", dest="to_date", type=_date, default=None, help="YYYY-MM-DD")
    note = referee_sub.add_parser("note", help="record why a referee setting was changed")
    note.add_argument("text", nargs="+")
    referee_sub.add_parser(
        "evaluate",
        help="the cards against your next-day answers, fixed in docs/preregistration/m12.md",
    )
    strength_commands.add_parser(sub, _date, _positive_int)
    return parser


COMMANDS = {
    "init": cmd_init,
    "fetch": cmd_fetch,
    "backfill": cmd_backfill,
    "import-fit": cmd_import_fit,
    "import-macrofactor": cmd_import_macrofactor,
    "probe": cmd_probe,
    "rebuild": cmd_rebuild,
    "summary": cmd_summary,
    "recovery": cmd_recovery,
    "exercises": cmd_exercises,
    "dashboard": cmd_dashboard,
    "update": cmd_update,
    "publish": cmd_publish,
    "today": cmd_today,
    "phase": cmd_phase,
}
AUTH_COMMANDS = {"set-key": cmd_auth_set_key, "check": cmd_auth_check}
REFEREE_COMMANDS = {
    None: cmd_referee,
    "replay": cmd_referee_replay,
    "review": cmd_referee_review,
    "note": cmd_referee_note,
    "evaluate": cmd_referee_evaluate,
}
JOURNAL_COMMANDS = {"set-token": cmd_journal_set_token, "sync": cmd_journal_sync}
NUTRITION_COMMANDS = {"review": cmd_nutrition_review}
MODEL_COMMANDS = {"compare": cmd_model_compare}
SCHEDULE_COMMANDS = {
    "install": cmd_schedule_install,
    "remove": cmd_schedule_remove,
    "status": cmd_schedule_status,
}


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "auth":
        handler = AUTH_COMMANDS[args.auth_command]
    elif args.command == "journal":
        handler = JOURNAL_COMMANDS[args.journal_command]
    elif args.command == "schedule":
        handler = SCHEDULE_COMMANDS[args.schedule_command]
    elif args.command == "referee":
        handler = REFEREE_COMMANDS[args.referee_command]
    elif args.command == "nutrition":
        handler = NUTRITION_COMMANDS[args.nutrition_command]
    elif args.command == "model":
        handler = MODEL_COMMANDS[args.model_command]
    elif args.command == "strength":
        handler = strength_commands.COMMANDS[args.strength_command]
    else:
        handler = COMMANDS[args.command]
    try:
        return handler(args)
    except (
        ConfigError,
        AuthError,
        GarminApiError,
        JournalError,
        SnapshotError,
        RefereeSettingsError,
        StrengthSettingsError,
        schedule.ScheduleError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
