"""M8b: `coach update` and `coach publish`, against in-memory stand-ins for Garmin and the Worker.
All data is synthetic; nothing touches the network."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytest

from coach import cli
from coach.config import Settings
from coach.ingest.garmin_api.auth import store_api_key
from coach.ingest.garmin_api.client import GarminClient
from coach.journal.client import store_service_token
from coach.phone import update
from coach.phone.update import FAILED, OK, SKIPPED, Run, Services, Step, run_update
from coach.recommend.settings import RefereeConfig
from coach.recommend.store import RefereeStore
from tests.conftest import (
    FAKE_API_KEY,
    FAKE_TOKEN,
    activity,
    activity_details,
    fit_file,
    zipped,
)

JOURNAL_URL = "https://coach-journal.example.workers.dev"
CLIENT_ID = "synthetic-client-id.access"
CLIENT_SECRET = "synthetic-client-secret-for-update-tests"
CET = timezone(timedelta(hours=1))
NOTE = "SENTINEL-NOTE-made-up"
PROBLEM_REFEREE = update.PROBLEM_TEXT["referee"]


def morning_entry(day: str, seq: int) -> dict:
    return {
        "id": str(uuid.UUID(int=seq)),
        "kind": "morning",
        "entry_date": day,
        "submitted_at_utc": f"{day}T05:30:00.000Z",
        "utc_offset_min": 60,
        "received_at_utc": f"{day}T05:30:01.000Z",
        "questions_version": 1,
        "answers": {
            "recovery": 6,
            "sleep_quality": 3,
            "fatigue": 2,
            "soreness": 1,
            "stress": 3,
            "illness": "none",
            "injury_running": "none",
            "injury_strength": "none",
            "saw_garmin_first": "no",
            "notes": NOTE,
        },
        "deleted_at_utc": None,
        "seq": seq,
    }


@dataclass
class FakeWorker:
    """The journal Worker's two service-token routes."""

    entries: list[dict] = field(default_factory=list)
    snapshot: bytes | None = None
    puts: int = 0
    put_status: int = 200

    def handler(self, request: httpx.Request) -> httpx.Response:
        if (
            request.headers.get("cf-access-client-id") != CLIENT_ID
            or request.headers.get("cf-access-client-secret") != CLIENT_SECRET
        ):
            return httpx.Response(403)
        if request.method == "GET" and request.url.path == "/api/entries":
            since = int(request.url.params["since"])
            newer = [e for e in self.entries if e["seq"] > since]
            last = newer[-1]["seq"] if newer else since
            return httpx.Response(200, json={"entries": newer, "next": last, "more": False})
        if request.method == "PUT" and request.url.path == "/api/snapshot":
            assert request.headers["content-type"] == "application/json"
            if self.put_status != 200:
                return httpx.Response(self.put_status)
            self.snapshot = request.content
            self.puts += 1
            return httpx.Response(200, json={"status": "replaced"})
        return httpx.Response(404)

    @property
    def published(self) -> dict:
        return json.loads(self.snapshot)


class Clock:
    def __init__(self, start: datetime):
        self.moment = start

    def __call__(self) -> datetime:
        return self.moment


@pytest.fixture
def phone_settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "TrainingData", db_dir=tmp_path / "local", journal_url=JOURNAL_URL
    )


@pytest.fixture
def world(fake_garmin, memory_keyring):
    store_api_key(FAKE_API_KEY)
    store_service_token(CLIENT_ID, CLIENT_SECRET)
    fake_garmin.fill(date(2026, 10, 1), date(2026, 11, 4))
    start = datetime(2026, 11, 3, 17, 0)
    fake_garmin.activities.append(activity(11, start, duration_s=1800.0))
    fake_garmin.details[11] = activity_details(11)
    fake_garmin.files[11] = zipped({"11_ACTIVITY.fit": fit_file(start, seconds=30)})
    worker = FakeWorker(entries=[morning_entry("2026-11-04", 1)])
    journal_host = urlparse(JOURNAL_URL).hostname

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.host == journal_host:
            return worker.handler(request)
        return fake_garmin.handler(request)

    http = httpx.Client(transport=httpx.MockTransport(handle))
    clock = Clock(datetime(2026, 11, 4, 18, 0, tzinfo=CET))
    services = Services(
        http,
        garmin_client=lambda h, token: GarminClient(
            h, token, min_interval_s=0, max_retries=0, sleep=lambda _s: None
        ),
        now=clock,
        sleep=lambda _s: None,
    )
    yield fake_garmin, worker, services, clock
    http.close()


def statuses(run: Run) -> list[tuple[str, str]]:
    return [(step.name, step.status) for step in run.steps]


STEPS_OK = [("fetch", OK), ("journal", OK), ("rebuild", OK)]


def test_a_run_fetches_syncs_rebuilds_and_publishes(world, phone_settings):
    _garmin, worker, services, _clock = world
    run = run_update(phone_settings, services)
    assert statuses(run) == [
        *STEPS_OK[:3],
        ("strength", SKIPPED),
        ("referee", SKIPPED),
        ("publish", OK),
    ]
    assert run.step("rebuild").detail == "all tables."
    published = worker.published
    assert published["today"] == "2026-11-04"
    assert published["published_at"] == "2026-11-04T18:00:00+01:00"
    assert published["problems"] == []
    garmin = next(s for s in published["sources"] if s["source"] == "Garmin")
    assert garmin["last_date"] == "2026-11-04"
    assert [d["date"] for d in published["sessions"]] == ["2026-11-03"]
    assert (phone_settings.backup_dir / "catalog.sqlite").exists()


def test_nothing_new_skips_the_rebuild_and_still_publishes(world, phone_settings):
    _garmin, worker, services, clock = world
    run_update(phone_settings, services)
    clock.moment += timedelta(hours=1)
    run = run_update(phone_settings, services)
    assert statuses(run) == [
        *STEPS_OK[:2],
        ("rebuild", SKIPPED),
        ("strength", SKIPPED),
        ("referee", SKIPPED),
        ("publish", OK),
    ]
    assert run.step("rebuild").detail == "nothing new."
    assert worker.puts == 2
    assert worker.published["published_at"] == "2026-11-04T19:00:00+01:00"  # when it checked


def test_a_journal_change_alone_rebuilds_only_journal_and_features(world, phone_settings):
    _garmin, worker, services, clock = world
    run_update(phone_settings, services)
    worker.entries.append(morning_entry("2026-11-03", 2))
    clock.moment += timedelta(hours=1)
    run = run_update(phone_settings, services)
    assert run.step("rebuild").status == OK
    assert run.step("rebuild").detail == "journal and feature tables."


def test_a_failed_fetch_still_syncs_and_publishes_with_true_dates(world, phone_settings):
    garmin, worker, services, clock = world
    run_update(phone_settings, services)
    garmin.token_status = 401  # the key expired
    worker.entries.append(morning_entry("2026-11-06", 2))
    clock.moment += timedelta(days=2)
    run = run_update(phone_settings, services)
    assert statuses(run) == [
        ("fetch", FAILED),
        *STEPS_OK[1:3],
        ("strength", SKIPPED),
        ("referee", SKIPPED),
        ("publish", OK),
    ]
    assert "rejected the API key" in run.step("fetch").detail
    published = worker.published
    assert published["today"] == "2026-11-06"
    garmin_source = next(s for s in published["sources"] if s["source"] == "Garmin")
    assert garmin_source["last_date"] == "2026-11-04"  # old data keeps its date
    assert published["night"]["date"] == "2026-11-04"
    assert published["problems"][0].startswith("The PC could not fetch from Garmin")
    assert "coach auth set-key" in published["problems"][0]


def test_a_fetch_failing_partway_still_rebuilds_what_arrived(world, phone_settings):
    garmin, _worker, services, _clock = world
    handler = garmin.handler

    def activities_down(request):
        if request.url.path.startswith("/activitylist-service"):
            return httpx.Response(503)
        return handler(request)

    garmin.handler = activities_down
    run = run_update(phone_settings, services)
    assert run.step("fetch").status == FAILED
    assert run.step("rebuild").detail == "all tables."  # the wellness data that came is used


def test_a_failed_publish_changes_nothing_locally(world, phone_settings):
    _garmin, worker, services, _clock = world
    run_update(phone_settings, services)
    worker.put_status = 500
    before = tree_digest(phone_settings)
    step = update.publish_only(phone_settings, services)
    assert step.status == FAILED and "HTTP 500" in step.detail
    assert tree_digest(phone_settings) == before


def tree_digest(settings: Settings) -> dict[str, str]:
    files = {}
    for root in (settings.data_dir, settings.db_dir):
        for path in sorted(root.rglob("*")):
            if path.is_file() and path.name != "update_log.jsonl":
                files[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files


def test_a_failed_publish_fails_the_run(world, phone_settings):
    _garmin, worker, services, _clock = world
    worker.put_status = 503
    run = run_update(phone_settings, services)
    assert [s.name for s in run.failed] == ["publish"]


SAFE_DETAIL = re.compile(
    r"^("
    r"\d{4}-\d{2}-\d{2} \.\. \d{4}-\d{2}-\d{2}: \d+ requests, \d+ new objects\."
    r"|\d+ changes in \d+ page\(s\), \d+ applied\.( \d+ fail local validation\.)?"
    r"|all tables\.|journal and feature tables\.|nothing new\."
    r"|\d+ bytes\.( \d+ referee cards\.)?( Strength plans\.)?|no journal_url in config\.toml\."
    r"|off \(\[referee\] enabled is not set in config\.toml\)\."
    r"|cards for \d{4}-\d{2}-\d{2} and \d{4}-\d{2}-\d{2}, \d+ new records\."
    # The strength planner (M15): its mode and counts, or why it is off; never a lift or a value.
    r"|off \(\[strength\] mode is not set in config\.toml\)\."
    r"|(practice|live): \d+ sessions planned\.( A new plan stored\.)?"
    r"|its rules file, tables or lifts have \d+ problems? \(`coach strength check` on the PC\)\. "
    r"The referee's own strength line stays\."
    r")$"
)


def test_the_log_holds_steps_counts_and_times_only(world, phone_settings):
    _garmin, worker, services, clock = world
    run_update(phone_settings, services)
    clock.moment += timedelta(hours=1)
    run_update(phone_settings, services)
    lines = phone_settings.update_log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    for line in lines:
        record = json.loads(line)
        assert set(record) == {"trigger", "started_at", "steps", "finished_at"}
        for step in record["steps"]:
            assert set(step) == {"name", "status", "detail", "seconds"}
            assert SAFE_DETAIL.match(step["detail"]), step["detail"]
    text = phone_settings.update_log_path.read_text(encoding="utf-8")
    assert NOTE not in text and NOTE not in worker.snapshot.decode()


def test_secrets_stay_in_credential_manager(world, phone_settings):
    garmin, worker, services, clock = world
    run_update(phone_settings, services)
    garmin.token_status = 401
    clock.moment += timedelta(hours=1)
    run_update(phone_settings, services)  # a failing run logs its error too
    secrets = [FAKE_API_KEY, FAKE_TOKEN, CLIENT_SECRET]
    for root in (phone_settings.data_dir, phone_settings.db_dir):
        for path in root.rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                for secret in secrets:
                    assert secret.encode() not in data, path
    for secret in secrets:
        assert secret.encode() not in worker.snapshot


def test_without_journal_url_the_phone_steps_are_skipped(world, tmp_path):
    _garmin, worker, services, _clock = world
    settings = Settings(data_dir=tmp_path / "TrainingData", db_dir=tmp_path / "local")
    run = run_update(settings, services)
    assert statuses(run) == [
        ("fetch", OK),
        ("journal", SKIPPED),
        ("rebuild", OK),
        ("strength", SKIPPED),
        ("referee", SKIPPED),
        ("publish", SKIPPED),
    ]
    assert run.failed == [] and worker.puts == 0


# --- the referee (M9) -------------------------------------------------------------------------


@pytest.fixture
def referee_settings(phone_settings) -> Settings:
    return replace(phone_settings, referee=RefereeConfig(enabled=True))


def test_with_the_referee_on_a_run_makes_and_publishes_two_cards(world, referee_settings):
    _garmin, worker, services, _clock = world
    run = run_update(referee_settings, services)
    assert statuses(run) == [
        *STEPS_OK,
        ("strength", SKIPPED),
        ("referee", OK),
        ("publish", OK),
    ]
    assert run.step("referee").detail == "cards for 2026-11-04 and 2026-11-05, 2 new records."
    assert run.step("publish").detail.endswith(" 2 referee cards.")
    cards = worker.published["cards"]
    assert [c["date"] for c in cards] == ["2026-11-04", "2026-11-05"]
    assert cards[0]["made_at"] == "2026-11-04T18:00:00+01:00"
    assert NOTE not in worker.snapshot.decode()
    with RefereeStore(referee_settings.referee_db_path) as store:
        assert len(store.cards()) == 2
        assert set(store.published()) == {c.id for c in store.cards()}
    assert (referee_settings.backup_dir / "referee.sqlite").exists()
    assert (referee_settings.processed_dir / "referee.parquet").exists()
    # M12 (acceptance 10): `coach update` neither reads nor writes the evaluation record.
    assert not referee_settings.evaluation_db_path.exists()
    assert not (referee_settings.backup_dir / "evaluation.sqlite").exists()


def test_the_phone_pick_is_recorded_on_the_next_run(world, referee_settings):
    _garmin, _worker, services, clock = world
    run_update(referee_settings, services)
    clock.moment += timedelta(hours=1)
    run = run_update(referee_settings, services)
    assert run.step("referee").detail.endswith(", 1 new records.")  # the phone's pick, no new card
    with RefereeStore(referee_settings.referee_db_path) as store:
        [shown] = store.shown()
        today_card = next(c for c in store.cards() if c.card_date == "2026-11-04")
        assert shown.card_id == today_card.id and shown.place == "phone"
        assert shown.check_in["recovery"] == 6 and "notes" not in shown.check_in
        assert len(store.cards()) == 2  # the same facts: no new card
        assert len(store.published()) == 2


def test_cards_that_cannot_be_made_are_said_on_the_phone(world, referee_settings, monkeypatch):
    _garmin, worker, services, _clock = world

    def broken(*_args, **_kwargs):
        raise ValueError("HRV 87")

    monkeypatch.setattr(update, "cards_for_update", broken)
    run = run_update(referee_settings, services)
    assert run.step("referee").status == FAILED
    assert run.step("referee").detail == "unexpected error (ValueError)."
    assert worker.published["cards"] == []
    assert PROBLEM_REFEREE in worker.published["problems"]


def test_with_the_referee_off_the_snapshot_has_no_cards(world, phone_settings):
    _garmin, worker, services, _clock = world
    run_update(phone_settings, services)
    assert "cards" not in worker.published
    assert not phone_settings.referee_db_path.exists()  # nothing made without the user


def test_a_second_run_at_the_same_time_is_skipped(world, phone_settings):
    garmin, _worker, services, _clock = world
    lock = update.lock_path(phone_settings)
    lock.parent.mkdir(parents=True)
    lock.touch()
    run = run_update(phone_settings, services)
    assert statuses(run) == [("start", SKIPPED)]
    assert garmin.requests == []
    assert lock.exists()  # the other run's lock is left alone


def test_a_lock_left_behind_is_taken_over(world, phone_settings):
    _garmin, _worker, services, _clock = world
    lock = update.lock_path(phone_settings)
    lock.parent.mkdir(parents=True)
    lock.touch()
    old = time.time() - update.LOCK_STALE_S - 60
    os.utime(lock, (old, old))
    run = run_update(phone_settings, services)
    assert run.step("publish").status == OK
    assert not lock.exists()


def test_waits_for_the_network_then_gives_up(phone_settings):
    ticks = iter(range(0, 1000, 5))
    answers = [OSError(), OSError(), None]

    def resolve(_host):
        answer = answers.pop(0) if answers else None
        if answer:
            raise answer

    slept = []
    services = Services(
        httpx.Client(), resolve=resolve, sleep=slept.append, clock=lambda: next(ticks)
    )
    step = update.wait_for_network(phone_settings, services)
    assert step.status == OK and len(slept) == 2

    def never(_host):
        raise OSError

    services.resolve = never
    step = update.wait_for_network(phone_settings, services, limit_s=30)
    assert step.status == FAILED and step.detail == "no network after 30 s."


def test_unexpected_errors_are_logged_by_type_only():
    assert update.error_text(ValueError("HRV 87 on 2026-11-04")) == "unexpected error (ValueError)."
    assert update.error_text(httpx.ConnectError("x")) == "network error (ConnectError)."


def test_the_command_fails_when_a_step_fails(monkeypatch, phone_settings, capsys):
    run = Run(
        "hand", "2026-11-04T18:00:00+01:00", [Step("fetch", FAILED, "x."), Step("publish", OK)]
    )
    run.finished_at = run.started_at
    monkeypatch.setattr(cli, "load_settings", lambda: phone_settings)
    monkeypatch.setattr(cli, "run_update", lambda *a, **k: run)
    assert cli.main(["update"]) == 1
    assert "fetch    failed" in capsys.readouterr().out
    run.steps[0].status = OK
    assert cli.main(["update"]) == 0


def test_the_scheduled_flag_waits_and_marks_the_trigger(monkeypatch, phone_settings):
    seen = {}

    def fake_run(settings, services, **kwargs):
        seen.update(kwargs)
        return Run("schedule", "t", [], "t")

    monkeypatch.setattr(cli, "load_settings", lambda: phone_settings)
    monkeypatch.setattr(cli, "run_update", fake_run)
    assert cli.main(["update", "--scheduled", "--days", "3"]) == 0
    assert seen == {"days": 3, "trigger": "schedule", "wait": True}
