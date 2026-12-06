"""SQLite catalog of every fetch: what was requested, when, and where the raw bytes are."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from coach.storage.sqlite_backup import backup_sqlite

_SCHEMA = """
CREATE TABLE IF NOT EXISTS fetches (
    id          INTEGER PRIMARY KEY,
    source      TEXT    NOT NULL,
    endpoint    TEXT    NOT NULL,
    params      TEXT    NOT NULL,
    fetched_at  TEXT    NOT NULL,
    http_status INTEGER NOT NULL,
    sha256      TEXT,
    raw_path    TEXT,
    is_new      INTEGER NOT NULL
)
"""


@dataclass(frozen=True)
class FetchRecord:
    id: int
    source: str
    endpoint: str
    params: dict
    fetched_at: str
    http_status: int
    sha256: str | None
    raw_path: str | None
    is_new: bool


class Catalog:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._conn = sqlite3.connect(path)
        self._conn.execute(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Catalog:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def record(
        self,
        *,
        source: str,
        endpoint: str,
        params: dict,
        fetched_at: str,
        http_status: int,
        sha256: str | None,
        raw_path: str | None,
        is_new: bool,
    ) -> None:
        self._conn.execute(
            "INSERT INTO fetches (source, endpoint, params, fetched_at, http_status, sha256,"
            " raw_path, is_new) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                source,
                endpoint,
                json.dumps(params, sort_keys=True),
                fetched_at,
                http_status,
                sha256,
                raw_path,
                int(is_new),
            ),
        )
        self._conn.commit()

    def fetches(self, source: str, endpoint: str) -> Iterator[FetchRecord]:
        """Fetches for one endpoint, oldest first (later snapshots override earlier ones)."""
        rows = self._conn.execute(
            "SELECT id, source, endpoint, params, fetched_at, http_status, sha256, raw_path,"
            " is_new FROM fetches WHERE source = ? AND endpoint = ? ORDER BY fetched_at, id",
            (source, endpoint),
        )
        for row in rows:
            yield FetchRecord(
                id=row[0],
                source=row[1],
                endpoint=row[2],
                params=json.loads(row[3]),
                fetched_at=row[4],
                http_status=row[5],
                sha256=row[6],
                raw_path=row[7],
                is_new=bool(row[8]),
            )

    def backup_to(self, dest: Path) -> None:
        backup_sqlite(self._conn, dest)
