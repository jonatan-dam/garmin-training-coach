"""``journal.sqlite`` → ``journal_morning`` and ``journal_sessions`` tables.

Deleted entries are dropped. Morning: if a date has several entries, the most recently
submitted one wins (``entries_for_date`` shows how many there were). Sessions: every entry is
kept. Unanswered optional fields are null.
"""

from __future__ import annotations

import pandas as pd

from coach.journal.questions import fields
from coach.journal.store import Entry

_META = (
    "entry_id",
    "entry_date",
    "submitted_at_utc",
    "submitted_local",
    "utc_offset_min",
    "source",
    "questions_version",
)


def _frame(kind: str, entries: list[Entry]) -> pd.DataFrame:
    spec = fields(kind)
    rows = [
        {
            "entry_id": e.id,
            "entry_date": e.entry_date,
            "submitted_at_utc": e.submitted_at_utc,
            "utc_offset_min": e.utc_offset_min,
            "source": e.source,
            "questions_version": e.questions_version,
            **{f["id"]: e.answers.get(f["id"]) for f in spec},
        }
        for e in entries
        if e.kind == kind and e.deleted_at_utc is None
    ]
    df = pd.DataFrame(
        rows, columns=[c for c in _META if c != "submitted_local"] + [f["id"] for f in spec]
    )
    df["entry_date"] = pd.to_datetime(df["entry_date"], format="%Y-%m-%d")
    df["submitted_at_utc"] = pd.to_datetime(df["submitted_at_utc"], utc=True, format="ISO8601")
    df["utc_offset_min"] = df["utc_offset_min"].astype("Int64")
    df["submitted_local"] = (
        df["submitted_at_utc"] + pd.to_timedelta(df["utc_offset_min"].astype("float"), unit="min")
    ).dt.tz_localize(None)
    df["questions_version"] = df["questions_version"].astype("int64")
    for f in spec:
        dtype = "Int64" if f["type"] == "scale" else "string"
        df[f["id"]] = df[f["id"]].replace("", None).astype(dtype)
    return df[list(_META) + [f["id"] for f in spec]].sort_values(
        ["entry_date", "submitted_at_utc", "entry_id"], ignore_index=True
    )


def build_morning(entries: list[Entry]) -> pd.DataFrame:
    df = _frame("morning", entries)
    counts = df.groupby("entry_date")["entry_id"].transform("count").astype("int64")
    df.insert(len(_META), "entries_for_date", counts)
    return df.drop_duplicates("entry_date", keep="last").reset_index(drop=True)


def build_sessions(entries: list[Entry]) -> pd.DataFrame:
    return _frame("session", entries)
