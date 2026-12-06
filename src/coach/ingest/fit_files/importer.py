"""Import local .fit / .zip files into the raw store, unchanged.

Only files holding at least one FIT activity file are accepted. Bytes already in the store
are skipped; an activity that is also downloaded via the API is merged in the transform,
where both copies are recognised by the FIT `file_id` (serial number + creation time).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from coach.ingest.fit_files import SOURCE
from coach.ingest.fit_files.decode import activity_payloads
from coach.storage.catalog import Catalog
from coach.storage.raw_store import RawStore

KIND = "local"
SUFFIXES = (".fit", ".zip")


@dataclass
class ImportStats:
    imported: list[str] = field(default_factory=list)
    already_imported: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)  # not a FIT activity file


def candidate_files(paths: Iterable[Path]) -> list[Path]:
    """The given files, plus .fit/.zip files found (recursively) in given folders."""
    found: list[Path] = []
    for path in paths:
        if path.is_dir():
            found += sorted(p for p in path.rglob("*") if p.suffix.lower() in SUFFIXES)
        else:
            found.append(path)
    return found


def import_files(
    paths: Iterable[Path], store: RawStore, catalog: Catalog, now: Callable[[], str]
) -> ImportStats:
    stats = ImportStats()
    known = {fetch.sha256 for fetch in catalog.fetches(SOURCE, KIND)}
    for path in candidate_files(paths):
        data = path.read_bytes()
        suffix = path.suffix.lower()
        if suffix not in SUFFIXES or not activity_payloads(data):
            stats.rejected.append(path.name)
            continue
        stored = store.put(data, SOURCE, KIND, suffix)
        if stored.sha256 in known:
            stats.already_imported.append(path.name)
            continue
        catalog.record(
            source=SOURCE,
            endpoint=KIND,
            params={"filename": path.name},
            fetched_at=now(),
            http_status=200,  # local import: always "OK"
            sha256=stored.sha256,
            raw_path=stored.relpath,
            is_new=stored.is_new,
        )
        known.add(stored.sha256)
        stats.imported.append(path.name)
    return stats
