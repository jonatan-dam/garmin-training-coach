"""Deterministic Parquet writing, so a rebuild from raw data reproduces identical files."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import pandas as pd

# Windows refuses to replace a file another process is reading (the dashboard, perhaps OneDrive),
# so a rebuild waits a few seconds for the reader before giving up.
REPLACE_ATTEMPTS = 50
REPLACE_DELAY_S = 0.1


def replace_with_retry(tmp: Path, path: Path, sleep: Callable[[float], None] = time.sleep) -> None:
    for attempt in range(1, REPLACE_ATTEMPTS + 1):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if attempt == REPLACE_ATTEMPTS:
                raise
            sleep(REPLACE_DELAY_S)


def write_parquet(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    df.reset_index(drop=True).to_parquet(tmp, engine="pyarrow", index=False)
    replace_with_retry(tmp, path)


def read_parquet(path: Path) -> pd.DataFrame:
    return pd.read_parquet(path, engine="pyarrow")
