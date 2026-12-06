"""``daily_load``: one row per date, per sport group and total, plus rolling features (M6 7–8).

Coverage (D34): a date is a watch day when Garmin's daily summary has data for it. A date is
observed when it is a watch day or has a session. On an observed date without sessions of a
group, that group's loads are 0 (rest); on an unobserved date they are null (unknown).

Within an observed date: `trimp` is the sum over sessions with TRIMP (null if the group has
sessions but none with TRIMP; `sessions_without_trimp` counts the gaps). `srpe_load` is null if
any session of the group that day lacks RPE (never imputed). Strength `working_sets` and
`tonnage_kg` are null if a strength session that day has no MacroFactor volume (e.g. a
Garmin-only session).

Rolling windows are trailing and include day D (a prediction on the morning of P uses rows up
to P−1, D31). A window value is null unless ≥ 6 of 7 (or ≥ 24 of 28) days are observed.

Office micro-sessions (D109) are counted on their own (`micro_sessions`), never in the session
counts, so they never make a date observed, never count among sessions without TRIMP and never
count toward D104's caps. A matched watch activity's TRIMP counts as measured; otherwise the
micro-session's estimate is `micro_load_estimate`, its own labelled part, known from the app's
log on every date. Their add and moved sets count in the strength volume.
"""

from __future__ import annotations

import pandas as pd

from coach.features.config import GROUPS, RUN_ALL, RUN_ALL_MEMBERS
from coach.features.strength import TONNAGE_SPLIT
from coach.transform import garmin

ALL_GROUPS = (*GROUPS, RUN_ALL)
DISTANCE_GROUPS = (*RUN_ALL_MEMBERS, RUN_ALL)
WINDOWS = {7: 6, 28: 24}  # window days → minimum observed days
MICRO_COLUMNS = ("micro_sessions", "micro_load_estimate")
# session_load column → daily_load column `strength_<name>` (D50).
_TONNAGE_PARTS = {
    "mf_tonnage_logged_kg": "tonnage_logged_kg",
    **{column: f"tonnage_{name}_kg" for name, column in TONNAGE_SPLIT.items()},
}


def _group_columns() -> dict[str, str]:
    columns: dict[str, str] = {}
    for g in ("total", *ALL_GROUPS):
        columns |= {
            f"{g}_sessions": "Int64",
            f"{g}_duration_s": "float64",
            f"{g}_trimp": "float64",
            f"{g}_srpe_load": "float64",
        }
        if g in DISTANCE_GROUPS:
            columns |= {f"{g}_distance_m": "float64", f"{g}_elevation_gain_m": "float64"}
    columns |= {
        "strength_working_sets": "float64",
        "strength_tonnage_kg": "float64",
        **{f"strength_{name}": "float64" for name in _TONNAGE_PARTS.values()},
        f"{RUN_ALL}_longest_s": "float64",
        "sessions_without_trimp": "Int64",
        "micro_sessions": "Int64",
        "micro_load_estimate": "float64",
    }
    return columns


def _rolling_columns() -> dict[str, str]:
    columns: dict[str, str] = {}
    for w in WINDOWS:
        columns[f"days_covered_{w}"] = "Int64"
    for w in WINDOWS:
        for g in ("total", *ALL_GROUPS):
            columns[f"{g}_trimp_{w}d"] = "float64"
        columns |= {
            f"{RUN_ALL}_distance_m_{w}d": "float64",
            f"{RUN_ALL}_elevation_gain_m_{w}d": "float64",
            f"strength_working_sets_{w}d": "float64",
            f"{RUN_ALL}_longest_s_{w}d": "float64",
        }
    columns |= {f"{g}_trimp_share_7d": "float64" for g in GROUPS}
    columns["trimp_7_28_ratio"] = "float64"
    return columns


DAILY_COLUMNS = {
    "date": "datetime64[us]",
    "watch_day": "boolean",
    "observed": "boolean",
    **_group_columns(),
    **_rolling_columns(),
}


def watch_days(daily: pd.DataFrame) -> pd.Series:
    """Dates (index) → True where the daily summary has any value."""
    if daily.empty:
        return pd.Series(dtype=bool)
    present = daily[list(garmin.DAILY_SUMMARY_COLUMNS)].notna().any(axis=1)
    return present.groupby(daily["calendar_date"]).any()


def _per_group(sessions: pd.DataFrame, dates: pd.DatetimeIndex) -> dict[str, pd.Series]:
    out: dict[str, pd.Series] = {}
    micro = (
        sessions["micro_session"].astype("boolean").fillna(False).astype(bool)
        if "micro_session" in sessions
        else pd.Series(False, index=sessions.index)
    )
    counted = ~micro
    s = sessions.assign(
        counted=counted,
        has_trimp=sessions["trimp"].notna() & counted,
        no_srpe=sessions["srpe_load"].isna() & counted,
        no_volume=sessions["mf_working_sets"].isna(),
    )
    members = {g: [g] for g in GROUPS} | {RUN_ALL: list(RUN_ALL_MEMBERS), "total": list(GROUPS)}
    for g, groups in members.items():
        part = s[s["sport_group"].isin(groups)]
        by_day = part.groupby("date")
        sessions_n = by_day["counted"].sum().reindex(dates, fill_value=0)
        with_trimp = by_day["has_trimp"].sum().reindex(dates, fill_value=0)
        trimp = by_day["trimp"].sum().reindex(dates, fill_value=0.0)
        out[f"{g}_sessions"] = sessions_n
        out[f"{g}_duration_s"] = by_day["duration_s"].sum().reindex(dates, fill_value=0.0)
        out[f"{g}_trimp"] = trimp.where(~((sessions_n > 0) & (with_trimp == 0)))
        srpe = by_day["srpe_load"].sum().reindex(dates, fill_value=0.0)
        lacking = by_day["no_srpe"].sum().reindex(dates, fill_value=0)
        out[f"{g}_srpe_load"] = srpe.where(lacking == 0)
        if g in DISTANCE_GROUPS:
            for column in ("distance_m", "elevation_gain_m"):
                out[f"{g}_{column}"] = by_day[column].sum().reindex(dates, fill_value=0.0)
        if g == RUN_ALL:
            out[f"{g}_longest_s"] = by_day["duration_s"].max().reindex(dates).fillna(0.0)
        if g == "strength":
            # Unknown (null) if a strength session that day has no MacroFactor volume.
            no_volume = by_day["no_volume"].sum().reindex(dates, fill_value=0)
            pairs = {
                "mf_working_sets": "working_sets",
                "mf_tonnage_kg": "tonnage_kg",
                **_TONNAGE_PARTS,
            }
            for source, target in pairs.items():
                total = by_day[source].sum().reindex(dates, fill_value=0.0)
                out[f"strength_{target}"] = total.where(no_volume == 0)
            # No exercise list: the split is unknown on every date, not 0 on rest days.
            if not s[list(TONNAGE_SPLIT.values())].notna().any(axis=None):
                for column in TONNAGE_SPLIT.values():
                    out[f"strength_{_TONNAGE_PARTS[column]}"] = pd.Series(float("nan"), index=dates)
        if g == "total":
            out["sessions_without_trimp"] = (sessions_n - with_trimp).astype("int64")
    small = s[micro]
    by_day = small.groupby("date")
    out["micro_sessions"] = by_day.size().reindex(dates, fill_value=0)
    unmeasured = small["load_estimate"].where(small["trimp"].isna())
    estimate = unmeasured.groupby(small["date"]).sum().reindex(dates, fill_value=0.0)
    out["micro_load_estimate"] = estimate
    return out


def _rolling(df: pd.DataFrame) -> pd.DataFrame:
    observed = df["observed"].astype("float64")
    for w, need in WINDOWS.items():
        covered = observed.rolling(w, min_periods=1).sum()
        df[f"days_covered_{w}"] = covered.astype("int64")
        ok = covered >= need
        sources = [f"{g}_trimp" for g in ("total", *ALL_GROUPS)] + [
            f"{RUN_ALL}_distance_m",
            f"{RUN_ALL}_elevation_gain_m",
            "strength_working_sets",
        ]
        for column in sources:
            df[f"{column}_{w}d"] = df[column].rolling(w, min_periods=1).sum().where(ok)
        # Strength volume: unknown if any observed day in the window has unknown volume.
        unknown = (df["observed"] & df["strength_working_sets"].isna()).astype("float64")
        has_unknown = unknown.rolling(w, min_periods=1).sum() > 0
        column = f"strength_working_sets_{w}d"
        df[column] = df[column].where(~has_unknown)
        longest = df[f"{RUN_ALL}_longest_s"].rolling(w, min_periods=1).max()
        df[f"{RUN_ALL}_longest_s_{w}d"] = longest.where(ok)
    total_7 = df["total_trimp_7d"]
    for g in GROUPS:
        df[f"{g}_trimp_share_7d"] = df[f"{g}_trimp_7d"] / total_7.where(total_7 > 0)
    chronic_week = df["total_trimp_28d"] / 4
    df["trimp_7_28_ratio"] = total_7 / chronic_week.where(chronic_week > 0)
    return df


def build_daily_load(sessions: pd.DataFrame, daily: pd.DataFrame) -> pd.DataFrame:
    if sessions.empty:
        return pd.DataFrame(columns=list(DAILY_COLUMNS)).astype(DAILY_COLUMNS)
    watch = watch_days(daily)
    first = sessions["date"].min()
    last = max(sessions["date"].max(), watch.index.max() if len(watch) else first)
    dates = pd.date_range(first, last, freq="D").astype("datetime64[us]")
    df = pd.DataFrame({"date": dates})
    df["watch_day"] = watch.reindex(dates, fill_value=False).to_numpy(dtype=bool)
    groups = _per_group(sessions, dates)
    df["observed"] = df["watch_day"].to_numpy() | (groups["total_sessions"].to_numpy() > 0)
    unobserved = ~df["observed"].to_numpy()
    for column, values in groups.items():
        values = values.astype("float64").to_numpy().copy()
        if column not in MICRO_COLUMNS:  # known from the app's log on every date (D109)
            values[unobserved] = float("nan")
        df[column] = values
    df = _rolling(df)
    return df[list(DAILY_COLUMNS)].astype(DAILY_COLUMNS)
