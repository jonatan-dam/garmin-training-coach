"""``daily_flags``: injury and illness per date (D36, M6 scope item 9).

Sources: the journal's morning check-in (latest entry of the date) and, for the past, the
optional user-maintained ``injury_periods.csv`` in the data folder (columns start, end,
affects = running / strength / both, level = limits / prevents, note; end inclusive, blank =
ongoing). The journal wins on dates it covers. No entry = null (unknown), never "healthy".
No features are computed from the flags in M6.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from coach.validate.checks import _issue

PERIODS_FILENAME = "injury_periods.csv"
PERIOD_COLUMNS = ["start", "end", "affects", "level", "note"]
AFFECTS = {"running": ("injury_running",), "strength": ("injury_strength",)}
AFFECTS["both"] = AFFECTS["running"] + AFFECTS["strength"]
LEVELS = ("limits", "prevents")  # same codes as the journal's injury options

FLAG_COLUMNS = {
    "date": "datetime64[us]",
    "injury_running": "string",  # journal codes: none / niggle / limits / prevents
    "injury_strength": "string",
    "illness": "string",  # none / above_neck / below_neck_or_fever
    "flag_source": "string",  # journal / periods / null
}


def read_injury_periods(path: Path) -> tuple[pd.DataFrame, list[dict]]:
    """Valid periods (start, end, affects, level) and an issue per invalid row."""
    columns = {
        "start": "datetime64[us]",
        "end": "datetime64[us]",
        "affects": "string",
        "level": "string",
    }
    empty = pd.DataFrame(columns=list(columns)).astype(columns)
    if not path.exists():
        return empty, []
    raw = pd.read_csv(path, dtype=str, keep_default_na=False)
    missing = [c for c in PERIOD_COLUMNS[:4] if c not in raw]
    if missing:
        issue = _issue(
            "injury_periods",
            "missing_column",
            PERIODS_FILENAME,
            ",".join(missing),
            "",
            f"expected columns {', '.join(PERIOD_COLUMNS)}; file ignored",
        )
        return empty, [issue]
    issues, rows = [], []
    for number, row in enumerate(raw.itertuples(index=False), start=2):  # line 1 = header
        start = pd.to_datetime(row.start.strip(), format="%Y-%m-%d", errors="coerce")
        end_text = row.end.strip()
        end = pd.to_datetime(end_text, format="%Y-%m-%d", errors="coerce") if end_text else None
        affects, level = row.affects.strip().lower(), row.level.strip().lower()
        problem = None
        if pd.isna(start) or (end_text and pd.isna(end)):
            problem = "dates must be YYYY-MM-DD"
        elif end is not None and end < start:
            problem = "end before start"
        elif affects not in AFFECTS:
            problem = "affects must be running, strength or both"
        elif level not in LEVELS:
            problem = "level must be limits or prevents"
        if problem:
            issues.append(_issue("injury_periods", "invalid_row", number, "", "", problem))
            continue
        rows.append({"start": start, "end": end, "affects": affects, "level": level})
    periods = pd.DataFrame(rows, columns=list(columns)).astype(columns) if rows else empty
    return periods, issues


def build_daily_flags(
    dates: pd.DatetimeIndex, morning: pd.DataFrame, periods: pd.DataFrame
) -> pd.DataFrame:
    """One row per date in `dates` ∪ journal dates ∪ (bounded) period dates."""
    all_dates = set(dates) | set(morning["entry_date"])
    last = max(all_dates) if all_dates else None
    for p in periods.itertuples():
        stop = p.end if pd.notna(p.end) else last
        if stop is not None and pd.notna(stop):
            all_dates |= set(pd.date_range(p.start, stop, freq="D"))
    if not all_dates:
        return pd.DataFrame(columns=list(FLAG_COLUMNS)).astype(FLAG_COLUMNS)
    index = pd.date_range(min(all_dates), max(all_dates), freq="D")
    df = pd.DataFrame(index=index, columns=list(FLAG_COLUMNS)[1:], dtype="object")

    severity = {"limits": 1, "prevents": 2}
    for p in periods.itertuples():  # overlapping periods: the more severe level wins
        stop = p.end if pd.notna(p.end) else index.max()
        span = (index >= p.start) & (index <= stop)
        for column in AFFECTS[p.affects]:
            current = df.loc[span, column]
            worse = current.map(lambda v: severity.get(v, 0)) < severity[p.level]
            df.loc[current[worse].index, column] = p.level
        df.loc[span, "flag_source"] = "periods"

    journal = morning.drop_duplicates("entry_date", keep="last").set_index("entry_date")
    journal = journal[journal.index.isin(index)]
    for column in ("injury_running", "injury_strength", "illness"):
        df.loc[journal.index, column] = journal[column].astype(object).to_numpy()
    df.loc[journal.index, "flag_source"] = "journal"

    df = df.rename_axis("date").reset_index()
    df["date"] = df["date"].astype("datetime64[us]")
    return df.astype(FLAG_COLUMNS)
