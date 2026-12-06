"""Import MacroFactor exports into the raw store, unchanged.

Each file is recognised by its name (``MacroFactor-<YYYYMMDDHHMMSS>.xlsx`` / ``.csv``) and
checked against the expected sheets and headers. A missing sheet or column is a warning, not
a failure: the file is still stored, and the transform treats what is absent as missing.
Bytes already in the store are skipped.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

import openpyxl

from coach.ingest.macrofactor import (
    FOOD_LOG,
    FOOD_LOG_SHEETS,
    KIND_BY_SUFFIX,
    SOURCE,
    WORKOUT_COLUMNS,
    export_time,
)
from coach.storage.catalog import Catalog
from coach.storage.raw_store import RawStore


@dataclass
class ImportStats:
    imported: list[str] = field(default_factory=list)
    already_imported: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)  # not a recognisable MacroFactor export
    warnings: list[str] = field(default_factory=list)


def candidate_files(paths: Iterable[Path]) -> list[Path]:
    """The given files, plus MacroFactor exports found (recursively) in given folders."""
    found: list[Path] = []
    for path in paths:
        if path.is_dir():
            found += sorted(p for p in path.rglob("MacroFactor-*") if export_time(p.name))
        else:
            found.append(path)
    return found


def food_log_headers(data: bytes) -> dict[str, list[str]]:
    """Header row of each allowlisted sheet present in a food-log workbook."""
    workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        headers = {}
        for sheet in FOOD_LOG_SHEETS:
            if sheet in workbook.sheetnames:
                first = next(workbook[sheet].iter_rows(max_row=1, values_only=True), ())
                headers[sheet] = [str(cell) for cell in first if cell is not None]
        return headers
    finally:
        workbook.close()


def workout_headers(data: bytes) -> list[str]:
    first_line = data.decode("utf-8-sig").splitlines()[:1]
    return next(csv.reader(first_line), [])


def _check(name: str, kind: str, data: bytes) -> tuple[list[str] | None, list[str]]:
    """(allowlisted sheets found, warnings); sheets is None if the file is not an export."""
    warnings = []
    if kind == FOOD_LOG:
        try:
            headers = food_log_headers(data)
        except Exception:  # not a readable workbook (openpyxl raises several types)
            return None, []
        if not headers:
            return None, []
        for sheet, columns in FOOD_LOG_SHEETS.items():
            if sheet not in headers:
                warnings.append(f"{name}: sheet '{sheet}' not found")
                continue
            missing = [c for c in columns if c not in headers[sheet]]
            if missing:
                warnings.append(f"{name}: sheet '{sheet}' lacks {', '.join(missing)}")
        return sorted(headers), warnings
    try:
        header = workout_headers(data)
    except UnicodeDecodeError:
        return None, []
    if "Date" not in header or "Exercise" not in header:
        return None, []
    missing = [c for c in WORKOUT_COLUMNS if c not in header]
    if missing:
        warnings.append(f"{name}: columns not found: {', '.join(missing)}")
    return [], warnings


def import_exports(
    paths: Iterable[Path], store: RawStore, catalog: Catalog, now: Callable[[], str]
) -> ImportStats:
    stats = ImportStats()
    known = {
        fetch.sha256 for kind in KIND_BY_SUFFIX.values() for fetch in catalog.fetches(SOURCE, kind)
    }
    for path in candidate_files(paths):
        exported = export_time(path.name)
        kind = KIND_BY_SUFFIX.get(path.suffix.lower())
        if exported is None or kind is None:
            stats.rejected.append(path.name)
            continue
        data = path.read_bytes()
        sheets, warnings = _check(path.name, kind, data)
        if sheets is None:
            stats.rejected.append(path.name)
            continue
        stored = store.put(data, SOURCE, kind, path.suffix.lower())
        if stored.sha256 in known:
            stats.already_imported.append(path.name)
            continue
        stats.warnings += warnings
        params = {"filename": path.name, "export_ts": exported.isoformat()}
        if kind == FOOD_LOG:
            params["sheets"] = sheets
        catalog.record(
            source=SOURCE,
            endpoint=kind,
            params=params,
            fetched_at=now(),
            http_status=200,  # local import: always "OK"
            sha256=stored.sha256,
            raw_path=stored.relpath,
            is_new=stored.is_new,
        )
        known.add(stored.sha256)
        stats.imported.append(path.name)
    return stats
