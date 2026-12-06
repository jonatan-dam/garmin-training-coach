"""Cache of decoded FIT files, so a rebuild decodes only files it has not seen before.

Decoding is the slow step of a rebuild (every FIT file, every time). The cache holds, per
stored raw object, the FIT-derived rows as typed DataFrames. It is derived data, never
authoritative: entries are keyed by the raw object's SHA-256 and by a key of the decoding
code (CACHE_VERSION, SDK and pandas versions, table columns), so deleting the cache only makes
the next rebuild slower. It lives in `db_dir` (local disk), not in the OneDrive data folder.

Entries are pickles written only by this module. Bump CACHE_VERSION whenever decode.py or
transform/fit.py change what they produce.
"""

from __future__ import annotations

import hashlib
import json
import pickle
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from importlib.metadata import version
from pathlib import Path

import pandas as pd

from coach.ingest.fit_files.decode import activity_payloads
from coach.transform import fit

CACHE_VERSION = 1


@dataclass(frozen=True)
class DecodedActivity:
    """One FIT activity's rows; `origin` and `activity_id` are filled in at build time."""

    identity: tuple
    start_utc: datetime | None
    file_row: dict
    records: pd.DataFrame
    laps: pd.DataFrame
    sets: pd.DataFrame


def _typed(rows: list[dict], columns: dict[str, str]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=list(columns)).astype(columns)


def decode_object(data: bytes) -> list[DecodedActivity]:
    """Decode a stored object (FIT file or zip) into rows for each FIT activity in it."""
    return [
        DecodedActivity(
            identity=activity.identity,
            start_utc=activity.start_utc,
            file_row=fit.file_row(activity, None, None),
            records=_typed(fit.record_rows(activity, None), fit.RECORD_COLUMNS),
            laps=_typed(fit.lap_rows(activity, None), fit.LAP_COLUMNS),
            sets=_typed(fit.set_rows(activity, None), fit.SET_COLUMNS),
        )
        for activity in activity_payloads(data)
    ]


def code_key() -> str:
    parts = {
        "cache": CACHE_VERSION,
        "sdk": version("garmin-fit-sdk"),
        "pandas": version("pandas"),
        "columns": [fit.FILE_COLUMNS, fit.RECORD_COLUMNS, fit.LAP_COLUMNS, fit.SET_COLUMNS],
    }
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]


class FitCache:
    def __init__(self, root: Path):
        self.dir = root / code_key()
        self.hits = 0
        self.misses = 0
        if root.exists():  # entries for older code can never be read again
            for stale in root.iterdir():
                if stale.is_dir() and stale != self.dir:
                    shutil.rmtree(stale)

    def get(self, sha256: str, load: Callable[[], bytes]) -> list[DecodedActivity]:
        """Cached rows for the raw object with this hash; decoded (and cached) on a miss."""
        path = self.dir / f"{sha256}.pkl"
        if path.exists():
            try:
                decoded = pickle.loads(path.read_bytes())
                self.hits += 1
                return decoded
            except Exception:  # unreadable entry (e.g. interrupted write): decode again
                pass
        decoded = decode_object(load())
        self.misses += 1
        self.dir.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".tmp")
        partial.write_bytes(pickle.dumps(decoded, protocol=pickle.HIGHEST_PROTOCOL))
        partial.replace(path)
        return decoded
