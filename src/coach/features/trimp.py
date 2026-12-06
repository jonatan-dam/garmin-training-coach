"""Heart-rate load per activity from FIT records: Banister TRIMP and time in HR zones (D35).

Each record's heart rate holds until the next record (time deltas, not sample counts, so a
watch recording every few seconds is weighted correctly). A gap above MAX_GAP_S between two
records (pause, lost signal) is not counted. With heart-rate reserve
``HRr = (HR − HR_rest) / (HR_max − HR_rest)``, clipped to 0..1::

    TRIMP = Σ minutes × HRr × 0.64 · e^(1.92 · HRr)

TRIMP and zones are null when less than MIN_HR_COVERAGE of the counted time has heart rate.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

MAX_GAP_S = 60.0
MIN_HR_COVERAGE = 0.80
# Zones as % of heart-rate reserve: z1 < 60, z2 60–70, z3 70–80, z4 80–90, z5 ≥ 90.
ZONE_EDGES = (0.60, 0.70, 0.80, 0.90)
ZONE_COLUMNS = [f"time_in_zone_{i}_s" for i in range(1, 6)]
HR_REST_WINDOW_DAYS = 30
HR_REST_MIN_DAYS = 7

HR_COLUMNS = {
    "activity_id": "Int64",
    "hr_coverage": "float64",
    "trimp": "float64",
    **{c: "float64" for c in ZONE_COLUMNS},
    "hr_above_max_s": "float64",
    "record_max_hr_bpm": "Int64",
}


def hr_rest_by_date(daily: pd.DataFrame, fallback: float) -> pd.DataFrame:
    """Per date D: median resting HR of D−30 … D−1 (only past days), else the fallback.

    Returns columns date, hr_rest_bpm, hr_rest_source (`trailing_median` / `fallback`) for
    every date from the first wellness date to the last + 1."""
    columns = {"date": "datetime64[us]", "hr_rest_bpm": "float64", "hr_rest_source": "string"}
    rhr = daily.set_index("calendar_date")["rhr_bpm"].astype("float64") if len(daily) else None
    if rhr is None or rhr.empty:
        return pd.DataFrame(columns=list(columns)).astype(columns)
    dates = pd.date_range(rhr.index.min(), rhr.index.max() + pd.Timedelta(days=1), freq="D")
    rhr = rhr[~rhr.index.duplicated()].reindex(dates)
    past = rhr.shift(1).rolling(HR_REST_WINDOW_DAYS, min_periods=HR_REST_MIN_DAYS)
    median = past.median()
    out = pd.DataFrame(
        {
            "date": dates,
            "hr_rest_bpm": median.fillna(fallback).to_numpy(),
            "hr_rest_source": np.where(median.notna(), "trailing_median", "fallback"),
        }
    )
    return out.astype(columns)


def primary_records(records: pd.DataFrame) -> pd.DataFrame:
    """Records of one FIT file per activity (the file with most records if several)."""
    linked = records[records["activity_id"].notna()]
    if linked.empty:
        return linked
    counts = linked.groupby(["activity_id", "fit_sha256"]).size().reset_index(name="n")
    counts = counts.sort_values(["activity_id", "n", "fit_sha256"], ascending=[True, False, True])
    chosen = counts.drop_duplicates("activity_id")
    keep = linked["fit_sha256"].isin(chosen["fit_sha256"])
    return linked[keep]


def activity_hr_load(records: pd.DataFrame, hr_rest: pd.Series, hr_max: float) -> pd.DataFrame:
    """One row per activity with records: coverage, TRIMP, zones, time above HR_max, max HR.

    `hr_rest` maps activity_id → resting HR for that session."""
    df = primary_records(records)[["activity_id", "time_utc", "heart_rate_bpm"]]
    if df.empty:
        return pd.DataFrame(columns=list(HR_COLUMNS)).astype(HR_COLUMNS)
    df = df.sort_values(["activity_id", "time_utc"], kind="stable")
    ids = df["activity_id"].to_numpy(dtype="int64")
    t = df["time_utc"].to_numpy(dtype="datetime64[us]").astype("int64") / 1e6
    hr = df["heart_rate_bpm"].astype("float64").to_numpy()
    # Duration of each sample: until the next sample of the same activity; last sample 0.
    dt = np.zeros(len(df))
    same = ids[1:] == ids[:-1]
    dt[:-1] = np.where(same, t[1:] - t[:-1], 0.0)
    dt[(dt > MAX_GAP_S) | (dt < 0)] = 0.0
    rest = pd.Series(ids).map(hr_rest).to_numpy(dtype="float64")
    has_hr = ~np.isnan(hr) & (hr > 0)
    hrr = np.clip((hr - rest) / (hr_max - rest), 0.0, 1.0)
    hrr = np.where(has_hr, hrr, np.nan)
    minutes = dt / 60.0
    weighted = np.where(has_hr, minutes * hrr * 0.64 * np.exp(1.92 * np.nan_to_num(hrr)), 0.0)
    zone = np.digitize(np.nan_to_num(hrr), ZONE_EDGES)  # 0..4
    frame = pd.DataFrame(
        {
            "activity_id": ids,
            "counted_s": dt,
            "hr_s": np.where(has_hr, dt, 0.0),
            "trimp": weighted,
            "above_s": np.where(has_hr & (hr > hr_max), dt, 0.0),
            "hr": np.where(has_hr, hr, np.nan),
        }
    )
    for i, column in enumerate(ZONE_COLUMNS):
        frame[column] = np.where(has_hr & (zone == i), dt, 0.0)
    sums = frame.groupby("activity_id").agg(
        counted_s=("counted_s", "sum"),
        hr_s=("hr_s", "sum"),
        trimp=("trimp", "sum"),
        hr_above_max_s=("above_s", "sum"),
        record_max_hr_bpm=("hr", "max"),
        **{c: (c, "sum") for c in ZONE_COLUMNS},
    )
    coverage = sums["hr_s"] / sums["counted_s"].where(sums["counted_s"] > 0)
    enough = coverage >= MIN_HR_COVERAGE
    sums["hr_coverage"] = coverage
    for column in ["trimp", *ZONE_COLUMNS]:
        sums[column] = sums[column].where(enough)
    sums["record_max_hr_bpm"] = sums["record_max_hr_bpm"].round()
    out = sums.reset_index()[list(HR_COLUMNS)]
    return out.astype(HR_COLUMNS)
