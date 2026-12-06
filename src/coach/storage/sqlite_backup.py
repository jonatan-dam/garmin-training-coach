"""Consistent SQLite copies for the OneDrive backup folder (D7)."""

from __future__ import annotations

import sqlite3
from pathlib import Path


def backup_sqlite(conn: sqlite3.Connection, dest: Path) -> None:
    """Copy via SQLite's backup API (safe to place in a synced folder, unlike copying the file)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.unlink(missing_ok=True)
    target = sqlite3.connect(tmp)
    try:
        conn.backup(target)
    finally:
        target.close()
    tmp.replace(dest)
