"""Incremental pull from the phone app into the raw store and ``journal.sqlite``.

The Worker numbers every change (new entry or deletion) with an increasing ``seq``.
``GET /api/entries?since=<cursor>`` returns changes after the cursor in pages of
``{"entries": [...], "next": <cursor>, "more": <bool>}``. Each page is saved unchanged in
the raw store and recorded in the catalog before it is applied.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime

from coach.journal.client import ENTRIES_PATH, JournalClient, JournalError
from coach.journal.questions import validate_answers
from coach.journal.store import Entry, JournalStore
from coach.storage.catalog import Catalog
from coach.storage.raw_store import RawStore

SOURCE = "journal_app"
MAX_PAGES = 1000  # guard against a cursor that never advances

_REQUIRED_KEYS = (
    "id",
    "kind",
    "entry_date",
    "submitted_at_utc",
    "utc_offset_min",
    "questions_version",
    "answers",
    "deleted_at_utc",
    "seq",
)


@dataclass
class SyncStats:
    pages: int = 0
    received: int = 0
    changed: int = 0
    invalid: list[str] = field(default_factory=list)  # entry ids whose answers fail validation


def parse_page(body: bytes, raw_path: str) -> tuple[list[Entry], int, bool]:
    try:
        payload = json.loads(body)
        items, next_cursor, more = payload["entries"], payload["next"], payload["more"]
    except (ValueError, KeyError, TypeError):
        raise JournalError("Journal app returned an unexpected response shape.") from None
    entries = []
    for item in items:
        missing = [k for k in _REQUIRED_KEYS if k not in item]
        if missing:
            raise JournalError(f"Journal entry is missing fields: {missing}.")
        entries.append(
            Entry(
                id=item["id"],
                source="app",
                kind=item["kind"],
                entry_date=item["entry_date"],
                submitted_at_utc=item["submitted_at_utc"],
                utc_offset_min=item["utc_offset_min"],
                questions_version=item["questions_version"],
                answers=item["answers"],
                deleted_at_utc=item["deleted_at_utc"],
                seq=item["seq"],
                raw_path=raw_path,
            )
        )
    return entries, next_cursor, bool(more)


def sync(
    client: JournalClient, raw: RawStore, catalog: Catalog, journal: JournalStore
) -> SyncStats:
    stats = SyncStats()
    for _ in range(MAX_PAGES):
        since = journal.cursor(SOURCE)
        response = client.entries_page(since)
        stored = raw.put(response.content, SOURCE, "entries")
        catalog.record(
            source=SOURCE,
            endpoint=ENTRIES_PATH,
            params={"since": since},
            fetched_at=datetime.now(UTC).isoformat(),
            http_status=response.status_code,
            sha256=stored.sha256,
            raw_path=stored.relpath,
            is_new=stored.is_new,
        )
        entries, next_cursor, more = parse_page(response.content, stored.relpath)
        if next_cursor < since or (more and next_cursor == since):
            raise JournalError("Journal app returned a cursor that does not advance.")
        stats.pages += 1
        stats.received += len(entries)
        live = [e for e in entries if e.deleted_at_utc is None]
        stats.invalid += [
            e.id for e in live if validate_answers(e.kind, e.answers, e.questions_version)
        ]
        stats.changed += journal.apply(entries, SOURCE, next_cursor)
        if not more:
            return stats
    raise JournalError(f"Stopped after {MAX_PAGES} pages; the cursor may not be advancing.")
