import sqlite3
from pathlib import Path

from coach.storage.catalog import Catalog
from coach.storage.raw_store import RawStore


def test_raw_store_keeps_bytes_identical(tmp_path: Path):
    store = RawStore(tmp_path)
    data = b'{"a": 1,  "b": [1, 2]}\r\n'
    stored = store.put(data, "src", "kind")
    assert stored.is_new
    assert store.read(stored.relpath) == data
    assert (tmp_path / stored.relpath).read_bytes() == data


def test_identical_bytes_are_stored_once(tmp_path: Path):
    store = RawStore(tmp_path)
    first = store.put(b"same", "src", "kind")
    second = store.put(b"same", "src", "kind")
    assert not second.is_new
    assert first.relpath == second.relpath
    assert len(list(tmp_path.rglob("*.json"))) == 1


def test_changed_content_is_a_new_snapshot(tmp_path: Path):
    store = RawStore(tmp_path)
    old = store.put(b"v1", "src", "kind")
    new = store.put(b"v2", "src", "kind")
    assert new.is_new and old.relpath != new.relpath
    assert store.read(old.relpath) == b"v1"


def test_catalog_orders_fetches_and_backs_up(tmp_path: Path):
    with Catalog(tmp_path / "catalog.sqlite") as catalog:
        for fetched_at in ("2026-01-02T00:00:00", "2026-01-01T00:00:00"):
            catalog.record(
                source="s",
                endpoint="e",
                params={"from": fetched_at},
                fetched_at=fetched_at,
                http_status=200,
                sha256="x",
                raw_path="p",
                is_new=True,
            )
        assert [f.fetched_at for f in catalog.fetches("s", "e")] == [
            "2026-01-01T00:00:00",
            "2026-01-02T00:00:00",
        ]
        backup = tmp_path / "backup" / "catalog.sqlite"
        catalog.backup_to(backup)
    with sqlite3.connect(backup) as conn:
        assert conn.execute("SELECT COUNT(*) FROM fetches").fetchone()[0] == 2
