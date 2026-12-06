"""Journal sync against an in-memory stand-in for the Worker's /api/entries endpoint."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

import httpx
import pytest

from coach import cli
from coach.journal.client import (
    JournalClient,
    JournalError,
    ServiceToken,
    load_service_token,
    store_service_token,
)
from coach.journal.store import JournalStore
from coach.journal.sync import sync
from coach.storage.catalog import Catalog
from coach.storage.raw_store import RawStore

BASE_URL = "https://coach-journal.example.workers.dev"
CLIENT_ID = "synthetic-client-id.access"
CLIENT_SECRET = "synthetic-client-secret-0123456789"


def app_entry(entry_id: str, seq: int, kind: str = "morning", **changes) -> dict:
    answers = (
        {
            "recovery": 6,
            "sleep_quality": 3,
            "fatigue": 2,
            "soreness": 1,
            "stress": 3,
            "illness": "none",
            "injury_running": "none",
            "injury_strength": "none",
            "saw_garmin_first": "no",
        }
        if kind == "morning"
        else {"sport": "run", "session_rpe": 3, "performance": 3}
    )
    entry = {
        "id": entry_id,
        "kind": kind,
        "entry_date": "2026-10-27",
        "submitted_at_utc": "2026-10-27T05:30:00.000Z",
        "utc_offset_min": 60,
        "received_at_utc": "2026-10-27T05:30:01.000Z",
        "questions_version": 1,
        "answers": answers,
        "deleted_at_utc": None,
        "seq": seq,
    }
    entry.update(changes)
    return entry


@dataclass
class FakeJournalApp:
    entries: list[dict] = field(default_factory=list)
    page_size: int = 2
    status: int | None = None  # forced response status
    requests: list[httpx.Request] = field(default_factory=list)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status is not None:
            return httpx.Response(self.status, headers={"location": "https://login.example"})
        if (
            request.headers.get("cf-access-client-id") != CLIENT_ID
            or request.headers.get("cf-access-client-secret") != CLIENT_SECRET
        ):
            return httpx.Response(403)
        assert request.url.path == "/api/entries"
        since = int(request.url.params["since"])
        newer = sorted((e for e in self.entries if e["seq"] > since), key=lambda e: e["seq"])
        page = newer[: self.page_size]
        body = {
            "entries": page,
            "next": page[-1]["seq"] if page else since,
            "more": len(newer) > len(page),
        }
        return httpx.Response(200, json=body)

    def http(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


@pytest.fixture
def parts(settings):
    raw = RawStore(settings.raw_dir)
    with Catalog(settings.catalog_path) as catalog, JournalStore(settings.journal_db_path) as j:
        yield raw, catalog, j


def run_sync(app: FakeJournalApp, parts):
    raw, catalog, journal = parts
    client = JournalClient(app.http(), BASE_URL, ServiceToken(CLIENT_ID, CLIENT_SECRET))
    return sync(client, raw, catalog, journal)


def test_pages_until_done_and_advances_cursor(parts):
    app = FakeJournalApp([app_entry(f"e{i}", seq=i) for i in range(1, 6)])
    stats = run_sync(app, parts)
    assert (stats.pages, stats.received, stats.changed, stats.invalid) == (3, 5, 5, [])
    assert [r.url.params["since"] for r in app.requests] == ["0", "2", "4"]
    journal = parts[2]
    assert journal.cursor("journal_app") == 5
    assert len(journal.entries()) == 5


def test_resync_is_idempotent(parts):
    app = FakeJournalApp([app_entry("e1", seq=1)])
    run_sync(app, parts)
    stats = run_sync(app, parts)
    assert (stats.received, stats.changed) == (0, 0)
    # Replaying an old page (cursor reset) must not change anything either.
    parts[2].apply(parts[2].entries(), "journal_app", 0)
    stats = run_sync(app, parts)
    assert (stats.received, stats.changed) == (1, 0)


def test_deletion_replaces_entry_with_tombstone(parts):
    app = FakeJournalApp([app_entry("e1", seq=1)])
    run_sync(app, parts)
    app.entries = [app_entry("e1", seq=2, deleted_at_utc="2026-10-27T06:00:00.000Z")]
    run_sync(app, parts)
    (entry,) = parts[2].entries()
    assert entry.deleted_at_utc == "2026-10-27T06:00:00.000Z" and entry.seq == 2


def test_raw_pages_are_stored_unchanged_and_cataloged(parts, settings):
    app = FakeJournalApp([app_entry("e1", seq=1)])
    run_sync(app, parts)
    raw, catalog, journal = parts
    records = list(catalog.fetches("journal_app", "/api/entries"))
    assert len(records) == 1
    body = json.loads(raw.read(records[0].raw_path))
    assert body["entries"][0]["id"] == "e1"
    assert journal.entries()[0].raw_path == records[0].raw_path


def test_invalid_answers_are_reported_not_dropped(parts):
    bad = app_entry("e1", seq=1)
    bad["answers"]["recovery"] = 42
    stats = run_sync(FakeJournalApp([bad]), parts)
    assert stats.invalid == ["e1"]
    assert len(parts[2].entries()) == 1


@pytest.mark.parametrize("status", [401, 403, 302])
def test_refused_token_gives_clear_error(parts, status):
    app = FakeJournalApp(status=status)
    with pytest.raises(JournalError, match="coach journal set-token"):
        run_sync(app, parts)


def test_wrong_secret_is_refused(parts):
    raw, catalog, journal = parts
    client = JournalClient(FakeJournalApp().http(), BASE_URL, ServiceToken(CLIENT_ID, "wrong"))
    with pytest.raises(JournalError, match="refused"):
        sync(client, raw, catalog, journal)


def test_non_advancing_cursor_is_an_error(parts):
    def handler(_request):
        return httpx.Response(200, json={"entries": [], "next": 0, "more": True})

    raw, catalog, journal = parts
    client = JournalClient(
        httpx.Client(transport=httpx.MockTransport(handler)),
        BASE_URL,
        ServiceToken(CLIENT_ID, CLIENT_SECRET),
    )
    with pytest.raises(JournalError, match="does not advance"):
        sync(client, raw, catalog, journal)


def test_service_token_round_trip_and_repr(memory_keyring):
    store_service_token(f" {CLIENT_ID} ", f"{CLIENT_SECRET}\n")
    token = load_service_token()
    assert (token.client_id, token.client_secret) == (CLIENT_ID, CLIENT_SECRET)
    assert CLIENT_SECRET not in repr(token)


def test_missing_service_token(memory_keyring):
    with pytest.raises(JournalError, match="coach journal set-token"):
        load_service_token()


# --- CLI ---------------------------------------------------------------------------------


@pytest.fixture
def configured(tmp_path, monkeypatch, memory_keyring, settings):
    config = tmp_path / "config.toml"
    config.write_text(
        f"data_dir = '{settings.data_dir}'\ndb_dir = '{settings.db_dir}'\n"
        f"journal_url = '{BASE_URL}'\n"
    )
    monkeypatch.setenv("COACH_CONFIG", str(config))
    store_service_token(CLIENT_ID, CLIENT_SECRET)
    app = FakeJournalApp(
        [
            app_entry("m1", seq=1),
            app_entry("s1", seq=2, kind="session"),
            app_entry("m2", seq=3, submitted_at_utc="2026-10-27T07:00:00.000Z"),
        ]
    )
    monkeypatch.setattr(cli, "_http", app.http)
    return settings


def test_cli_sync_builds_tables_and_backup(configured, capsys):
    assert cli.main(["journal", "sync"]) == 0
    out = capsys.readouterr().out
    assert "Synced: 3 changes" in out
    assert "Journal: 1 morning entries, 1 session entries." in out
    assert (configured.backup_dir / "journal.sqlite").exists()
    assert (configured.processed_dir / "journal_morning.parquet").exists()
    assert cli.main(["summary"]) == 0
    assert "journal_morning: 1 entries, dates 2026-10-27 .. 2026-10-27" in capsys.readouterr().out


def test_cli_sync_never_writes_secret(configured, capsys):
    cli.main(["journal", "sync"])
    captured = capsys.readouterr()
    assert CLIENT_SECRET not in captured.out + captured.err
    for root in (configured.data_dir, configured.db_dir):
        for path in root.rglob("*"):
            if path.is_file():
                assert CLIENT_SECRET.encode() not in path.read_bytes(), path


def test_cli_sync_without_url_explains(tmp_path, monkeypatch, memory_keyring, settings, capsys):
    config = tmp_path / "config.toml"
    config.write_text(f"data_dir = '{settings.data_dir}'\ndb_dir = '{settings.db_dir}'\n")
    monkeypatch.setenv("COACH_CONFIG", str(config))
    assert cli.main(["journal", "sync"]) == 1
    assert "journal_url" in capsys.readouterr().err
