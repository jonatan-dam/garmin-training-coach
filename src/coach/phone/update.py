"""`coach update` (M8b, D56): fetch, journal sync, rebuild and publish in one run.

Run by hand, by the sign-in schedule (`coach schedule`) and, in M8c, by a wake. Each step is
reported, and a failure in one does not stop the rest: a failed fetch still syncs the journal and
publishes what exists, with its true dates. With nothing new fetched and no journal change the
rebuild is skipped, and the snapshot is still published, so the phone shows when the PC checked.

The log (`update_log.jsonl`, on local disk) holds step names, outcomes, counts and times. Error
texts are kept only from the project's own errors, which never contain secrets or health values;
anything else is logged by its type alone.
"""

from __future__ import annotations

import json
import os
import socket
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import httpx

from coach.analysis import views
from coach.config import ConfigError, Settings
from coach.ingest.garmin_api import SOURCE as GARMIN_SOURCE
from coach.ingest.garmin_api.auth import AccessToken, AuthError, exchange_token, load_api_key
from coach.ingest.garmin_api.client import GarminApiError, GarminClient
from coach.ingest.garmin_api.endpoints import BASE_URL, DAILY_SUMMARIES
from coach.ingest.garmin_api.fetch import Fetcher
from coach.journal.client import JournalClient, JournalError, ServiceToken, load_service_token
from coach.journal.store import JournalStore
from coach.journal.sync import sync as sync_journal
from coach.phone.snapshot import SnapshotError, build_snapshot, encode
from coach.pipeline import export_referee, rebuild, rebuild_features, rebuild_journal
from coach.recommend.referee import cards_for_update
from coach.recommend.settings import RefereeSettingsError
from coach.recommend.store import Card, RefereeStore
from coach.storage.catalog import Catalog
from coach.storage.raw_store import RawStore
from coach.strength.settings import StrengthSettingsError
from coach.transform.build import build_activities


class StrengthOff(Exception):
    """The strength planner cannot make plans: its folder has problems (its own message)."""


OK, FAILED, SKIPPED = "ok", "failed", "skipped"
DEFAULT_DAYS = 7
SAFE_ERRORS: tuple[type[BaseException], ...] = (
    ConfigError,
    AuthError,
    GarminApiError,
    JournalError,
    SnapshotError,
    RefereeSettingsError,
    StrengthSettingsError,
    StrengthOff,
)
NETWORK_WAIT_S = 120
NETWORK_POLL_S = 5
LOCK_STALE_S = 30 * 60  # the schedule's time limit: a lock older than this was left behind
LOG_KEEP_LINES = 500
PROBLEM_MAX_CHARS = 300

PROBLEM_TEXT = {
    "fetch": "The PC could not fetch from Garmin at its last check: {error} The numbers below "
    "are from the data it already had.",
    "journal": "The PC could not sync the journal at its last check: {error}",
    "rebuild": "The PC could not rebuild its tables at its last check, so some numbers may be "
    "older than the update time.",
    "referee": "The PC could not make the referee's cards at its last check.",
    "strength": "The strength planner is off at the PC's last check: {error}",
}


class UpdateBusy(Exception):
    """Another `coach update` is running."""


@dataclass
class Step:
    name: str
    status: str = SKIPPED
    detail: str = ""  # counts, or one of the project's own error texts: never a health value
    seconds: float = 0.0


@dataclass
class Run:
    trigger: str  # "hand" or "schedule"
    started_at: str
    steps: list[Step] = field(default_factory=list)
    finished_at: str | None = None

    @property
    def failed(self) -> list[Step]:
        return [step for step in self.steps if step.status == FAILED]

    def step(self, name: str) -> Step | None:
        return next((step for step in self.steps if step.name == name), None)


def _local_now() -> datetime:
    return datetime.now().astimezone()


def _resolve(host: str) -> None:
    socket.getaddrinfo(host, 443)


@dataclass
class Services:
    """Everything that reaches outside the PC or reads the clock; tests replace these."""

    http: httpx.Client
    garmin_client: Callable[[httpx.Client, AccessToken], GarminClient] = GarminClient
    api_key: Callable[[], str] = load_api_key
    service_token: Callable[[], ServiceToken] = load_service_token
    now: Callable[[], datetime] = _local_now
    resolve: Callable[[str], object] = _resolve
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic


def error_text(exc: BaseException) -> str:
    """Only the project's own messages are kept; other errors could quote data."""
    if isinstance(exc, SAFE_ERRORS):
        return str(exc)
    if isinstance(exc, httpx.TransportError):
        return f"network error ({type(exc).__name__})."
    return f"unexpected error ({type(exc).__name__})."


class _Timer:
    def __init__(self, step: Step, clock: Callable[[], float]):
        self.step, self.clock = step, clock

    def __enter__(self) -> Step:
        self.began = self.clock()
        return self.step

    def __exit__(self, kind, exc, _tb) -> bool:
        self.step.seconds = round(self.clock() - self.began, 1)
        if exc is not None and isinstance(exc, Exception):
            self.step.status = FAILED
            self.step.detail = error_text(exc)
            return True  # recorded: the run goes on with the next step
        return False


# --- the steps -------------------------------------------------------------------------------


def wait_for_network(settings: Settings, services: Services, limit_s: float = NETWORK_WAIT_S):
    """After sign-in the network can take a moment: wait until the hosts resolve, or give up."""
    hosts = [urlparse(BASE_URL).hostname]
    if settings.journal_url:
        hosts.append(urlparse(settings.journal_url).hostname)
    step = Step("network")
    began = services.clock()
    while True:
        try:
            for host in hosts:
                services.resolve(host)
        except OSError:
            if services.clock() - began >= limit_s:
                step.status, step.detail = FAILED, f"no network after {limit_s:.0f} s."
                break
            services.sleep(NETWORK_POLL_S)
            continue
        step.status = OK
        break
    step.seconds = round(services.clock() - began, 1)
    return step


def fetch_step(
    settings: Settings, services: Services, catalog: Catalog, start: date, end: date
) -> tuple[Step, int]:
    """Garmin for the range, and each new activity's details and file. Returns the step and the
    number of new raw objects saved, counted even when the step fails partway."""
    step = Step("fetch")
    fetcher = None
    with _Timer(step, services.clock):
        token = exchange_token(services.http, services.api_key())
        client = services.garmin_client(services.http, token)
        fetcher = Fetcher(client, RawStore(settings.raw_dir), catalog)
        stats = fetcher.fetch_range(start, end)
        known = build_activities(fetcher.store, catalog)["activity_id"]
        per_activity = fetcher.fetch_activities(int(i) for i in known)
        step.status = OK
        step.detail = (
            f"{start} .. {end}: {stats.requests + per_activity.requests} requests, "
            f"{fetcher.new_objects_saved} new objects."
        )
    return step, (fetcher.new_objects_saved if fetcher else 0)


def journal_step(settings: Settings, services: Services, catalog: Catalog) -> tuple[Step, int]:
    """New phone entries into journal.sqlite. Returns the step and the number of changes."""
    step = Step("journal")
    if not settings.journal_url:
        step.detail = "no journal_url in config.toml."
        return step, 0
    changed = 0
    with _Timer(step, services.clock):
        token = services.service_token()
        with JournalStore(settings.journal_db_path) as journal:
            client = JournalClient(services.http, settings.journal_url, token)
            stats = sync_journal(client, RawStore(settings.raw_dir), catalog, journal)
            changed = stats.changed
            if changed:
                journal.backup_to(settings.backup_dir / settings.journal_db_path.name)
        step.status = OK
        step.detail = f"{stats.received} changes in {stats.pages} page(s), {changed} applied."
        if stats.invalid:
            step.detail += f" {len(stats.invalid)} fail local validation."
    return step, changed


def rebuild_step(
    settings: Settings, services: Services, catalog: Catalog, new_objects: int, changed: int
) -> Step:
    """Everything after new Garmin data; only journal and features after journal changes alone."""
    step = Step("rebuild")
    if not new_objects and not changed:
        step.detail = "nothing new."
        return step
    with _Timer(step, services.clock):
        if new_objects:
            rebuild(settings, catalog)
            rebuild_journal(settings)
            step.detail = "all tables."
        else:
            rebuild_journal(settings)
            rebuild_features(settings)
            step.detail = "journal and feature tables."
        catalog.backup_to(settings.backup_dir / settings.catalog_path.name)
        step.status = OK
    return step


def _tables(settings: Settings) -> views.Tables:
    tables = views.load_tables(settings.processed_dir)
    if tables.nothing_built:
        raise SnapshotError("no processed tables yet: run `coach fetch` or `coach rebuild`.")
    if tables.busy:
        raise SnapshotError("a rebuild is replacing tables right now; the next run publishes.")
    return tables


def referee_step(
    settings: Settings, services: Services, planner: dict | None = None
) -> tuple[Step, list[Card] | None]:
    """M9: record what the phone showed since the last run, then make today's and tomorrow's
    cards. Off until `[referee] enabled = true`; then None cards means none could be made.
    `planner`: the strength planner's facts once it is live (rules version 3 from the switch
    date, M15 D106), from `strength_step`."""
    step = Step("referee")
    if not settings.referee.enabled:
        step.detail = "off ([referee] enabled is not set in config.toml)."
        return step, None
    made: list[Card] = []
    with _Timer(step, services.clock):
        tables = _tables(settings)
        with RefereeStore(settings.referee_db_path) as store:
            made, added = cards_for_update(
                store, tables, services.now(), settings.referee.settings, planner
            )
            if added:
                store.backup_to(settings.backup_dir / settings.referee_db_path.name)
        export_referee(settings)
        step.status = OK
        step.detail = f"cards for {made[0].card_date} and {made[1].card_date}, {added} new records."
    return step, made


def strength_step(settings: Settings, services: Services):
    """M15: the strength plans for the phone. Off until `[strength] mode` is practice or live.
    Returns the step, what was made (None: nothing to publish) and, once live, the planner's
    facts for the referee's cards (None: the cards keep M9's strength line). It runs before the
    referee's step, so the cards follow the plan the phone gets."""
    from coach.strength.service import plan_for_update

    step = Step("strength")
    config = settings.strength
    if not config.on:
        step.detail = "off ([strength] mode is not set in config.toml)."
        return step, None, None
    made = planner = None
    with _Timer(step, services.clock):
        tables = _tables(settings)
        made, planner = plan_for_update(settings, tables, services.now())
        if made.block is None:
            count = len(made.problems)
            raise StrengthOff(
                f"its rules file, tables or lifts have {count} problem{'' if count == 1 else 's'} "
                "(`coach strength check` on the PC). The referee's own strength line stays."
            )
        step.status = OK
        step.detail = f"{config.mode}: {len(made.block['sessions'])} sessions planned."
        if made.stored:
            step.detail += " A new plan stored."
    return step, made, planner


def last_garmin_fetch(catalog: Catalog) -> datetime | None:
    """When Garmin last answered a daily-summary request."""
    newest = None
    for fetch in catalog.fetches(GARMIN_SOURCE, DAILY_SUMMARIES.name):  # oldest first
        if 200 <= fetch.http_status < 300:
            newest = fetch.fetched_at
    return datetime.fromisoformat(newest).astimezone() if newest else None


def problems_for(run: Run) -> list[str]:
    """Plain texts for the phone about what failed in this run."""
    texts = []
    for name, template in PROBLEM_TEXT.items():
        step = run.step(name)
        if step is not None and step.status == FAILED:
            texts.append(template.format(error=step.detail)[:PROBLEM_MAX_CHARS])
    return texts


def publish_step(
    settings: Settings,
    services: Services,
    catalog: Catalog,
    today: date,
    problems: list[str],
    cards: list[Card] | None = None,
    strength=None,
) -> Step:
    """The snapshot from the processed tables, sent to the Worker. Locally it only records which
    referee cards were published (M9), so the phone's picks can be reconstructed later.
    `cards`: None leaves the cards out of the snapshot (the referee is off). `strength`: what the
    strength planner made (M15); None leaves its block out."""
    step = Step("publish")
    if not settings.journal_url:
        step.detail = "no journal_url in config.toml."
        return step
    with _Timer(step, services.clock):
        tables = _tables(settings)
        published_at = services.now()
        snapshot = build_snapshot(
            tables,
            today,
            settings.recovery,
            published_at=published_at,
            garmin_fetched_at=last_garmin_fetch(catalog),
            problems=problems,
            cards=None if cards is None else [card.plan for card in cards],
            strength=None if strength is None else strength.block,
        )
        body = encode(snapshot)
        JournalClient(services.http, settings.journal_url, services.service_token()).put_snapshot(
            body
        )
        if cards:
            with RefereeStore(settings.referee_db_path) as store:
                store.add_published(
                    [card.id for card in cards], published_at.isoformat(timespec="seconds")
                )
        if strength is not None and strength.plan_id is not None:
            from coach.strength.store import StrengthStore

            with StrengthStore(settings.strength_db_path) as store:
                store.add_published(strength.plan_id, published_at.isoformat(timespec="seconds"))
        step.status = OK
        step.detail = f"{len(body)} bytes."
        if cards is not None:
            step.detail += f" {len(cards)} referee cards."
        if strength is not None:
            step.detail += " Strength plans."
    return step


# --- the run ---------------------------------------------------------------------------------


class UpdateLock:
    """One `coach update` at a time: the schedule ignores a second start, and this covers a run
    by hand at the same moment. A lock older than the schedule's time limit was left behind."""

    def __init__(self, path: Path, now: Callable[[], float] = time.time):
        self.path, self.now = path, now

    def __enter__(self) -> UpdateLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                return self
            except FileExistsError:
                try:
                    age = self.now() - self.path.stat().st_mtime
                except FileNotFoundError:
                    continue
                if age < LOCK_STALE_S:
                    raise UpdateBusy("Another `coach update` is running.") from None
                self.path.unlink(missing_ok=True)
        raise UpdateBusy("Another `coach update` is running.")

    def __exit__(self, *_exc) -> None:
        self.path.unlink(missing_ok=True)


def lock_path(settings: Settings) -> Path:
    return settings.db_dir / "update.lock"


def run_update(
    settings: Settings,
    services: Services,
    *,
    days: int = DEFAULT_DAYS,
    trigger: str = "hand",
    wait: bool = False,
) -> Run:
    """Every step in order; the run is logged whatever happens."""
    run = Run(trigger, services.now().isoformat(timespec="seconds"))
    try:
        with UpdateLock(lock_path(settings)):
            _steps(settings, services, run, days, wait)
    except UpdateBusy as busy:
        run.steps.append(Step("start", SKIPPED, str(busy)))
    finally:
        run.finished_at = services.now().isoformat(timespec="seconds")
        write_log(settings.update_log_path, run)
    return run


def _steps(settings: Settings, services: Services, run: Run, days: int, wait: bool) -> None:
    if wait:
        run.steps.append(wait_for_network(settings, services))
    today = services.now().date()
    start = today - timedelta(days=days - 1)
    settings.db_dir.mkdir(parents=True, exist_ok=True)
    with Catalog(settings.catalog_path) as catalog:
        fetched, new_objects = fetch_step(settings, services, catalog, start, today)
        run.steps.append(fetched)
        synced, changed = journal_step(settings, services, catalog)
        run.steps.append(synced)
        run.steps.append(rebuild_step(settings, services, catalog, new_objects, changed))
        planned, strength, planner = strength_step(settings, services)
        run.steps.append(planned)
        refereed, cards = referee_step(settings, services, planner)
        run.steps.append(refereed)
        if settings.referee.enabled and cards is None:
            cards = []  # the cards could not be made: the phone says so, from `problems`
        run.steps.append(
            publish_step(settings, services, catalog, today, problems_for(run), cards, strength)
        )


def publish_only(settings: Settings, services: Services) -> Step:
    """`coach publish`: the snapshot from the tables as they are, without fetching. With the
    referee on, today's and tomorrow's cards are made (or reused) first, after the strength
    plans they follow."""
    planned, strength, planner = strength_step(settings, services)
    refereed, cards = referee_step(settings, services, planner)
    if settings.referee.enabled and cards is None:
        cards = []
    problems = [PROBLEM_TEXT["referee"]] if refereed.status == FAILED else []
    if planned.status == FAILED:
        problems.append(PROBLEM_TEXT["strength"].format(error=planned.detail)[:PROBLEM_MAX_CHARS])
    with Catalog(settings.catalog_path) as catalog:
        return publish_step(
            settings, services, catalog, services.now().date(), problems, cards, strength
        )


# --- the log ---------------------------------------------------------------------------------


def write_log(path: Path, run: Run) -> None:
    """Append one line per run; keep the newest LOG_KEEP_LINES."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(asdict(run), ensure_ascii=False)
    with path.open("a", encoding="utf-8") as log:
        log.write(line + "\n")
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) > 2 * LOG_KEEP_LINES:
        path.write_text("\n".join(lines[-LOG_KEEP_LINES:]) + "\n", encoding="utf-8")


def last_run(path: Path) -> dict | None:
    if not path.exists():
        return None
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    try:
        return json.loads(lines[-1]) if lines else None
    except ValueError:
        return None


def run_text(record: dict) -> str:
    """One line per step, for the terminal and `coach schedule status`."""
    lines = [f"{record['trigger']} run, {record['started_at']} .. {record['finished_at']}"]
    for step in record["steps"]:
        detail = f" {step['detail']}" if step["detail"] else ""
        lines.append(f"  {step['name']:8} {step['status']:7} {step['seconds']:5.1f} s{detail}")
    return "\n".join(lines)
