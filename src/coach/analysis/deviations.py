"""Text reports on the recovery tables: `coach recovery` and the `coach summary` section (M7).

Context is reported as what was present, next to how common it is on other days (D42). The
rates use the whole history, so they are report text only and never a model feature.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

FOOTER = (
    "Seen together in your data; this does not show what caused it. Scores compare a value "
    "with your own recent normal. They do not say whether tiredness is physical or mental, "
    "and they are not medical advice."
)
LABELS = {
    "hrv_last_night_avg": "HRV",
    "rhr_bpm": "Resting HR",
    "sleep_s": "Sleep",
    "stress_avg": "Stress",
    "body_battery_max": "Body Battery",
}
WORSE_WORD = {
    "hrv_last_night_avg": "low-HRV",
    "rhr_bpm": "high-resting-HR",
    "sleep_s": "short-sleep",
    "stress_avg": "high-stress",
}
CONTEXT_LABELS = {
    "hard_day_before": "hard day before",
    "load_rising": "load rising",
    "short_sleep": "short sleep",
    "weekend_night": "weekend night",
    "illness": "illness logged",
    "injury": "injury logged",
}
# Known only for part of the history (check-in days, logged periods), so a rate would cover
# fewer days than the n beside it and could read as a finding. Shown as present, without rates.
NO_RATES = ("illness", "injury")
FLAGGED = ("notable", "large")
MIN_DAYS_FOR_RATES = 10


def _value(metric: str, value: float) -> str:
    if pd.isna(value):
        return "-"
    if metric == "sleep_s":
        minutes = round(value / 60)
        return f"{minutes // 60}h{minutes % 60:02d}"
    return f"{value:.0f}"


def _metric_line(row) -> str:
    label = f"{LABELS[row.metric]:<13}"
    if pd.isna(row.value):
        return f"  {label}no data"
    text = f"  {label}{_value(row.metric, row.value):>6}"
    if row.partial:
        return f"{text}  day not finished: no score yet"
    if pd.isna(row.score):
        return f"{text}  no baseline yet"
    text += f"  usual {_value(row.metric, row.baseline_median):>5}  {row.score:+.1f}"
    if pd.notna(row.level) and row.level != "none":
        text += f"  {row.level}"
    if pd.notna(row.sustained) and row.sustained:
        text += f"  (7-day trend {row.trend_score:+.1f}: sustained)"
    return text


def _rate(column: pd.Series) -> str:
    known = column.dropna()
    return f"{known.astype(bool).mean():.0%}" if len(known) >= MIN_DAYS_FOR_RATES else "too few"


@dataclass(frozen=True)
class ContextRates:
    """What was present on one flagged day, with how common each is on flagged and other days."""

    metric: str
    word: str  # low-HRV, short-sleep, ...
    flagged_days: int
    # One row per context with rates: `context`, `label`, `on_flagged`, `on_other` (text).
    rates: pd.DataFrame
    too_few_days: bool  # too few flagged days: the labels stand without rates
    logged: list[str]  # illness and injury: present on that day, never with rates


def context_rates(metric: str, row, baseline: pd.DataFrame, daily: pd.DataFrame) -> ContextRates:
    """The one source of these rates, for `coach recovery` and the dashboard. `row` is the day's
    `daily_recovery` row. Same device era only; the whole history, so never a model feature."""
    present = [c for c in CONTEXT_LABELS if pd.notna(row[c]) and bool(row[c])]
    present = [c for c in present if not (metric == "sleep_s" and c == "short_sleep")]
    rated = [c for c in present if c not in NO_RATES]
    part = baseline[(baseline["metric"] == metric) & baseline["score"].notna()]
    part = part[part["device_era"].eq(row["device_era"])] if pd.notna(row["device_era"]) else part
    flagged_dates = part.loc[part["level"].isin(FLAGGED), "date"]
    other_dates = part.loc[~part["level"].isin(FLAGGED), "date"]
    context = daily.set_index("date")
    flagged, other = context.reindex(flagged_dates), context.reindex(other_dates)
    rates = pd.DataFrame(
        [
            {
                "context": c,
                "label": CONTEXT_LABELS[c],
                "on_flagged": _rate(flagged[c]),
                "on_other": _rate(other[c]),
            }
            for c in rated
        ],
        columns=["context", "label", "on_flagged", "on_other"],
    )
    return ContextRates(
        metric,
        WORSE_WORD[metric],
        len(flagged),
        rates,
        len(flagged) < MIN_DAYS_FOR_RATES,
        [CONTEXT_LABELS[c] for c in present if c in NO_RATES],
    )


def _context_lines(metric: str, row, baseline: pd.DataFrame, daily: pd.DataFrame) -> list[str]:
    found = context_rates(metric, row, baseline, daily)
    lines = []
    if len(found.rates) and found.too_few_days:
        names = ", ".join(found.rates["label"])
        lines.append(f"    Also present: {names} (too few {found.word} days to compare rates)")
    elif len(found.rates):
        lines.append(
            f"    Also present      on {found.word} days (n={found.flagged_days})   on other days"
        )
        for rate in found.rates.itertuples():
            lines.append(f"      {rate.label:<18}{rate.on_flagged:>6}{'':14}{rate.on_other:>6}")
    if found.logged:
        lines.append(f"    Also present: {', '.join(found.logged)}")
    return lines


def render_recovery(baseline: pd.DataFrame, daily: pd.DataFrame, days: int = 7) -> str:
    if daily.empty:
        return "No recovery data yet. Run `coach rebuild`."
    recent = daily.sort_values("date").tail(days)
    lines = ["Recovery. Score: spreads from your usual; + = worse than usual."]
    for _, row in recent.iterrows():
        row = row.astype("object")
        lines += ["", f"{row['date'].date()} {row['date'].day_name()[:3]}"]
        for metric_row in baseline[baseline["date"] == row["date"]].itertuples():
            lines.append(_metric_line(metric_row))
            if pd.notna(metric_row.level) and metric_row.level in FLAGGED:
                lines += _context_lines(metric_row.metric, row, baseline, daily)
        if pd.notna(row["autonomic_level"]) and row["autonomic_level"] != "none":
            lines.append(f"  HRV and resting HR together: {row['autonomic_level']}")
        if pd.notna(row["subjective_level"]):
            reasons = row["subjective_reasons"]
            lines.append(
                f"  Check-in: {reasons}" if pd.notna(reasons) else "  Check-in: nothing flagged"
            )
    lines += ["", FOOTER]
    return "\n".join(lines)


def recovery_summary(
    baseline: pd.DataFrame | None, daily: pd.DataFrame | None, wellness: pd.DataFrame
) -> list[str]:
    if baseline is None or baseline.empty:
        return ["recovery_baseline: no data (run `coach rebuild`)"]
    lines = ["recovery per metric and era (days with a value / with a score; notable+ / large):"]
    era = baseline["device_era"].fillna("none")
    for (metric, era_name), part in baseline.groupby(["metric", era], sort=True):
        scored = part["score"].notna().sum()
        if not part["value"].notna().any():
            continue
        levels = part["level"].value_counts()
        rates = "no levels"
        if scored and levels.sum():
            notable = (levels.get("notable", 0) + levels.get("large", 0)) / scored
            rates = f"{notable:.1%} / {levels.get('large', 0) / scored:.1%}"
        lines.append(
            f"  {metric:20} {era_name:9} {part['value'].notna().sum():>5} / {scored:>5}   {rates}"
        )
    if daily is not None and len(daily):
        eras = daily["device_era"].fillna("none")
        for era_name, part in daily.groupby(eras, sort=True):
            for family in ("autonomic", "sleep", "stress", "subjective"):
                counts = part[f"{family}_level"].value_counts()
                total = counts.sum()
                if not total:
                    continue
                parts = ", ".join(f"{k} {v / total:.1%}" for k, v in counts.sort_index().items())
                lines.append(f"  family {family}, {era_name}: {parts} (of {total} days)")
    hrv = baseline[baseline["metric"] == "hrv_last_night_avg"].set_index("date")
    status = wellness.set_index("calendar_date")["hrv_status"].reindex(hrv.index)
    known = hrv["level"].notna() & status.notna()
    if known.any():
        lines.append("our HRV level vs Garmin hrv_status (a comparison; neither is ground truth):")
        table = pd.crosstab(hrv.loc[known, "level"], status[known])
        lines.append("  level     " + " ".join(f"{c:>11}" for c in table.columns))
        for level, row in table.iterrows():
            lines.append(f"  {level:9} " + " ".join(f"{v:>11}" for v in row))
    return lines
