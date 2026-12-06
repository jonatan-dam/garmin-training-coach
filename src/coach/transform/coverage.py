"""Coverage per calendar year: what was requested, what came back, and which devices recorded.

Built from the processed tables only, so it is rebuilt with them.
"""

from __future__ import annotations

import pandas as pd

from coach.transform import garmin

COVERAGE_COLUMNS = {
    "year": "Int64",
    "days_requested": "Int64",
    "days_daily_summary": "Int64",
    "days_sleep": "Int64",
    "days_hrv": "Int64",
    "activities": "Int64",
    "with_details": "Int64",
    "with_fit": "Int64",
    "with_watch_rpe": "Int64",
    "devices": "string",  # FIT `file_id` product with file counts, most first: "<product> (n), ..."
}
WELLNESS_GROUPS = {
    "days_daily_summary": garmin.DAILY_SUMMARY_COLUMNS,
    "days_sleep": garmin.SLEEP_COLUMNS,
    "days_hrv": garmin.HRV_COLUMNS,
}


def _devices(products: pd.Series) -> str | None:
    counts = products.dropna().value_counts()
    counts = counts.sort_index(kind="stable").sort_values(ascending=False, kind="stable")
    return ", ".join(f"{product} ({n})" for product, n in counts.items()) or None


def build_coverage(
    daily: pd.DataFrame, activities: pd.DataFrame, fit_files: pd.DataFrame
) -> pd.DataFrame:
    day_year = daily["calendar_date"].dt.year
    activity_year = activities["start_local"].dt.year
    file_year = fit_files["start_utc"].dt.year
    years = sorted(set(day_year.dropna()) | set(activity_year.dropna()) | set(file_year.dropna()))
    with_fit = activities["activity_id"].isin(fit_files["activity_id"].dropna())
    rows = []
    for year in years:
        days = daily[day_year == year]
        in_year = activity_year == year
        row = {"year": year, "days_requested": len(days)}
        for name, columns in WELLNESS_GROUPS.items():
            row[name] = int(days[list(columns)].notna().any(axis=1).sum())
        row |= {
            "activities": int(in_year.sum()),
            "with_details": int(activities.loc[in_year, "has_details"].fillna(False).sum()),
            "with_fit": int((with_fit & in_year).sum()),
            "with_watch_rpe": int(activities.loc[in_year, "self_eval_rpe_raw"].notna().sum()),
            "devices": _devices(fit_files.loc[file_year == year, "product"]),
        }
        rows.append(row)
    return pd.DataFrame(rows, columns=list(COVERAGE_COLUMNS)).astype(COVERAGE_COLUMNS)
