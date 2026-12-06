"""Recovery baselines, deviation scores, levels and context (M7, D38–D43).

A pure function of its input tables. For each metric and date:

- baseline: median and spread (MAD × 1.4826) of the previous `baseline_days` calendar days,
  D itself excluded, same device era only, null below `baseline_min_values` values;
- score: distance from the baseline in spreads, with + always meaning worse than usual;
- trend: the 7-day median (≥ 5 values) against the baseline as it stood before those 7 days.

Levels describe a value against the person's own recent normal. They are not a diagnosis, and
they do not say what kind of tiredness is involved or what caused it. Garmin's scores are
inputs, not ground truth.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from coach.features.config import RecoveryConfig, device_era
from coach.validate.checks import _issue

MORNING = "morning"
END_OF_DAY = "end_of_day"
MAD_TO_SD = 1.4826
TREND_DAYS = 7
TREND_MIN_VALUES = 5
HARD_DAY_WINDOW = 60
HARD_DAY_MIN_VALUES = 30
HARD_DAY_QUANTILE = 0.8
LOAD_RISING_RATIO = 1.3
JOURNAL_WINDOW = 28
JOURNAL_MIN_ENTRIES = 14


@dataclass(frozen=True)
class Metric:
    worse: int  # +1: higher is worse; −1: lower is worse
    min_spread: float
    known_by: str
    has_level: bool = True


METRICS = {
    "hrv_last_night_avg": Metric(-1, 3.0, MORNING),
    "rhr_bpm": Metric(1, 1.5, END_OF_DAY),
    "sleep_s": Metric(-1, 1200.0, MORNING),
    "stress_avg": Metric(1, 3.0, END_OF_DAY),
    # A Garmin composite overlapping HRV and sleep: a score for context, never a level.
    "body_battery_max": Metric(-1, 5.0, END_OF_DAY, has_level=False),
}

# D43: fixed cut-offs from the journal's scale anchors, no baseline.
SUBJECTIVE_LOW = {"recovery": 3, "sleep_quality": 2}
SUBJECTIVE_HIGH = {"fatigue": 4, "soreness": 4, "stress": 4}
JOURNAL_SCALES = ("recovery", "sleep_quality", "fatigue", "soreness", "stress")

BASELINE_COLUMNS = {
    "date": "datetime64[us]",
    "metric": "string",
    "device_era": "string",
    "known_by": "string",
    "partial": "boolean",
    "value": "float64",
    "baseline_median": "float64",
    "baseline_spread": "float64",
    "baseline_n": "Int64",
    "score": "float64",
    "level": "string",
    "trend_7d": "float64",
    "trend_score": "float64",
    "sustained": "boolean",
}
CONTEXT_COLUMNS = (
    "hard_day_before",
    "load_rising",
    "short_sleep",
    "weekend_night",
    "illness",
    "injury",
)
DAILY_RECOVERY_COLUMNS = {
    "date": "datetime64[us]",
    "device_era": "string",
    "autonomic_level": "string",
    "sleep_level": "string",
    "stress_level": "string",
    "subjective_level": "string",
    "subjective_reasons": "string",
    **dict.fromkeys(CONTEXT_COLUMNS, "boolean"),
    **{f"journal_{s}": "float64" for s in JOURNAL_SCALES},
    **{f"journal_{s}_vs_usual": "float64" for s in JOURNAL_SCALES},
    "saw_garmin_first": "string",
}


def _empty(columns: dict[str, str]) -> pd.DataFrame:
    return pd.DataFrame(columns=list(columns)).astype(columns)


def _mad(window: np.ndarray) -> float:
    values = window[~np.isnan(window)]
    return float(np.median(np.abs(values - np.median(values))))


def era_by_date(dates: pd.DatetimeIndex, fit_files: pd.DataFrame) -> pd.Series:
    """The device of the newest FIT file on or before each date; before the first: the first."""
    files = fit_files.dropna(subset=["start_utc", "product"]).sort_values("start_utc")
    if files.empty:
        return pd.Series(pd.NA, index=dates, dtype="object")
    days = files["start_utc"].dt.tz_localize(None).dt.normalize()
    eras = pd.Series(files["product"].map(device_era).to_numpy(), index=days.to_numpy())
    eras = eras[~eras.index.duplicated(keep="last")].sort_index()
    return eras.reindex(eras.index.union(dates)).ffill().bfill().reindex(dates)


def partial_dates(dates: pd.DatetimeIndex, summary_fetched: pd.Series | None) -> pd.Series:
    """True where the newest daily-summary fetch came before the date ended (UTC midnight).

    Local dates are compared against UTC. That is exact or cautious at UTC offsets ≥ 0; at
    negative offsets (travel to the Americas), a fetch late on the local day counts as final.
    """
    if summary_fetched is None or summary_fetched.empty:
        return pd.Series(False, index=dates)
    fetched = summary_fetched.reindex(dates)
    ended = pd.Series(dates + pd.Timedelta(days=1), index=dates)
    return fetched.notna() & (fetched < ended)


def _score_segment(values: pd.Series, metric: Metric, config: RecoveryConfig) -> pd.DataFrame:
    days, need = config.baseline_days, config.baseline_min_values
    rolling = values.rolling(days, min_periods=need)
    median = rolling.median().shift(1)
    spread = (rolling.apply(_mad, raw=True) * MAD_TO_SD).shift(1).clip(lower=metric.min_spread)
    count = values.notna().astype("float64").rolling(days, min_periods=1).sum().shift(1)
    trend = values.rolling(TREND_DAYS, min_periods=TREND_MIN_VALUES).median()
    before = TREND_DAYS - 1  # the baseline as of the window's first day ends before the window
    return pd.DataFrame(
        {
            "baseline_median": median,
            "baseline_spread": spread,
            "baseline_n": count.fillna(0.0),
            "score": metric.worse * (values - median) / spread,
            "trend_7d": trend,
            "trend_score": metric.worse * (trend - median.shift(before)) / spread.shift(before),
        }
    )


def _level(score: pd.Series, config: RecoveryConfig) -> pd.Series:
    out = pd.Series(pd.NA, index=score.index, dtype="string")
    out[score.notna()] = "none"
    out[score >= config.notable] = "notable"
    out[score >= config.large] = "large"
    return out


def _build_baseline(
    wellness: pd.DataFrame,
    dates: pd.DatetimeIndex,
    eras: pd.Series,
    partial: pd.Series,
    config: RecoveryConfig,
) -> pd.DataFrame:
    table = wellness.drop_duplicates("calendar_date", keep="last").set_index("calendar_date")
    key = eras.astype("object").where(eras.notna(), "?")
    segments = (key != key.shift()).cumsum()
    frames = []
    for name, metric in METRICS.items():
        if name in table:
            raw = table[name].astype("float64").reindex(dates)
        else:  # a source (e.g. sleep or HRV) was never fetched
            raw = pd.Series(float("nan"), index=dates)
        hidden = partial if metric.known_by == END_OF_DAY else pd.Series(False, index=dates)
        usable = raw.where(~hidden)
        parts = [
            _score_segment(part, metric, config) for _, part in usable.groupby(segments, sort=False)
        ]
        df = pd.concat(parts).reindex(dates)
        df.insert(0, "value", raw)
        df.insert(0, "partial", hidden.to_numpy())
        df.insert(0, "known_by", metric.known_by)
        df.insert(0, "device_era", eras.astype("object"))
        df.insert(0, "metric", name)
        if metric.has_level:
            df["level"] = _level(df["score"], config)
            sustained = df["trend_score"] >= config.sustained
            df["sustained"] = sustained.astype("boolean").where(df["trend_score"].notna())
        else:
            df["level"] = pd.NA
            df["sustained"] = pd.NA
        frames.append(df.rename_axis("date").reset_index())
    out = pd.concat(frames, ignore_index=True)
    out["date"] = out["date"].astype("datetime64[us]")
    return out[list(BASELINE_COLUMNS)].astype(BASELINE_COLUMNS)


def _autonomic(hrv: pd.Series, rhr: pd.Series, config: RecoveryConfig) -> pd.Series:
    """One family, so one signal is not counted twice. Strong needs both metrics."""
    known = hrv.notna() | rhr.notna()
    high_hrv, high_rhr = hrv >= config.notable, rhr >= config.notable
    out = pd.Series(pd.NA, index=hrv.index, dtype="string")
    out[known] = "none"
    out[high_hrv | high_rhr] = "notable"
    out[high_hrv & high_rhr] = "strong"
    return out


def _journal_columns(dates: pd.DatetimeIndex, morning: pd.DataFrame) -> pd.DataFrame:
    entries = morning.drop_duplicates("entry_date", keep="last").set_index("entry_date")
    out = pd.DataFrame(index=dates)
    for scale in JOURNAL_SCALES:
        values = entries[scale].astype("float64").reindex(dates)
        usual = values.rolling(JOURNAL_WINDOW, min_periods=JOURNAL_MIN_ENTRIES).median().shift(1)
        out[f"journal_{scale}"] = values
        out[f"journal_{scale}_vs_usual"] = values - usual
    out["saw_garmin_first"] = entries["saw_garmin_first"].astype("object").reindex(dates)

    def reasons(row) -> str | None:
        hits = []
        for scale, limit in SUBJECTIVE_LOW.items():
            if pd.notna(row[scale]) and row[scale] <= limit:
                hits.append(f"{scale} {int(row[scale])}")
        for scale, limit in SUBJECTIVE_HIGH.items():
            if pd.notna(row[scale]) and row[scale] >= limit:
                hits.append(f"{scale} {int(row[scale])}")
        if pd.notna(row["illness"]) and row["illness"] != "none":
            hits.append("illness")
        return ", ".join(hits)

    text = entries.apply(reasons, axis=1) if len(entries) else pd.Series(dtype="object")
    text = text.reindex(dates).astype("object")
    out["subjective_reasons"] = text.where(text.notna() & (text != ""), None)
    level = pd.Series(pd.NA, index=dates, dtype="string")
    level[text.notna()] = "none"
    level[text.notna() & (text != "")] = "notable"
    out["subjective_level"] = level
    return out


def _known_bool(condition: pd.Series, known: pd.Series) -> pd.Series:
    return condition.astype("boolean").where(known)


def _context(
    dates: pd.DatetimeIndex,
    daily_load: pd.DataFrame,
    flags: pd.DataFrame,
    sleep_score: pd.Series,
    config: RecoveryConfig,
) -> pd.DataFrame:
    load = daily_load.set_index("date").reindex(dates)
    trimp = load["total_trimp"].astype("float64")
    # On each date, the cut-off from the 60 days before it. Comparing D−1's load with the
    # cut-off stored on D−1 keeps D−1 out of its own reference.
    cutoff = (
        trimp.rolling(HARD_DAY_WINDOW, min_periods=HARD_DAY_MIN_VALUES)
        .quantile(HARD_DAY_QUANTILE)
        .shift(1)
    )
    hard = _known_bool(trimp > cutoff, trimp.notna() & cutoff.notna()).shift(1)
    ratio = load["trimp_7_28_ratio"].astype("float64").shift(1)
    out = pd.DataFrame(index=dates)
    out["hard_day_before"] = hard
    out["load_rising"] = _known_bool(ratio > LOAD_RISING_RATIO, ratio.notna())
    out["short_sleep"] = _known_bool(sleep_score >= config.notable, sleep_score.notna())
    out["weekend_night"] = pd.Series(dates.day_of_week >= 5, index=dates).astype("boolean")

    day_flags = flags.set_index("date").reindex(dates)
    illness = day_flags["illness"].astype("object")
    out["illness"] = _known_bool(illness.ne("none") & illness.notna(), illness.notna())
    limited = ("limits", "prevents")
    running = day_flags["injury_running"].astype("object")
    strength = day_flags["injury_strength"].astype("object")
    out["injury"] = _known_bool(
        running.isin(limited) | strength.isin(limited), running.notna() | strength.notna()
    )
    return out


def _date_range(wellness: pd.DataFrame, morning: pd.DataFrame) -> pd.DatetimeIndex:
    present = [name for name in METRICS if name in wellness]
    has_metric = wellness[present].notna().any(axis=1)
    first_dates = list(wellness.loc[has_metric, "calendar_date"]) + list(morning["entry_date"])
    if not first_dates:
        return pd.DatetimeIndex([])
    last = max([*wellness["calendar_date"], *morning["entry_date"]])
    return pd.date_range(min(first_dates), last, freq="D")


def build_recovery(
    wellness: pd.DataFrame,
    daily_load: pd.DataFrame,
    flags: pd.DataFrame,
    morning: pd.DataFrame,
    fit_files: pd.DataFrame,
    config: RecoveryConfig,
    summary_fetched: pd.Series | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, list[dict]]:
    """`recovery_baseline`, `daily_recovery` and their validation issues."""
    dates = _date_range(wellness, morning)
    if dates.empty:
        return _empty(BASELINE_COLUMNS), _empty(DAILY_RECOVERY_COLUMNS), []
    eras = era_by_date(dates, fit_files)
    partial = partial_dates(dates, summary_fetched)
    baseline = _build_baseline(wellness, dates, eras, partial, config)

    by_metric = {
        name: part.set_index("date").reindex(dates) for name, part in baseline.groupby("metric")
    }
    daily = pd.DataFrame(index=dates)
    daily["device_era"] = eras.astype("object")
    daily["autonomic_level"] = _autonomic(
        by_metric["hrv_last_night_avg"]["score"], by_metric["rhr_bpm"]["score"], config
    )
    daily["sleep_level"] = by_metric["sleep_s"]["level"]
    daily["stress_level"] = by_metric["stress_avg"]["level"]
    daily = daily.join(_journal_columns(dates, morning))
    daily = daily.join(_context(dates, daily_load, flags, by_metric["sleep_s"]["score"], config))
    daily = daily.rename_axis("date").reset_index()
    daily["date"] = daily["date"].astype("datetime64[us]")
    daily = daily[list(DAILY_RECOVERY_COLUMNS)].astype(DAILY_RECOVERY_COLUMNS)

    issues = []
    key = eras.astype("object").where(eras.notna(), "?")
    switches = key[(key != key.shift()) & key.shift().notna()]
    for date, era in switches.items():
        detail = "recovery baselines restart here: no window crosses a device change"
        issues.append(_issue("recovery", "device_switch", date.date(), "", era, detail))
    for date in partial[partial].index:
        detail = "fetched before the day ended: no resting HR, stress or Body Battery score yet"
        issues.append(_issue("recovery", "partial_day", date.date(), "", "", detail))
    return baseline, daily, issues
