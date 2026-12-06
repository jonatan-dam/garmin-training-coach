"""Build the M6 training-load tables from processed tables (a pure function of its inputs)."""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from coach.features.config import LoadConfig, RecoveryConfig
from coach.features.daily import build_daily_load
from coach.features.flags import build_daily_flags
from coach.features.recovery import build_recovery
from coach.features.sessions import build_session_load
from coach.validate.checks import _issue

FEATURE_TABLE_FILES = {
    "session_load": "session_load.parquet",
    "daily_load": "daily_load.parquet",
    "daily_flags": "daily_flags.parquet",
    "recovery_baseline": "recovery_baseline.parquet",
    "daily_recovery": "daily_recovery.parquet",
}
# Validation report `table` values produced here (replaced when only features are rebuilt).
FEATURE_REPORT_TABLES = (
    "session_load",
    "journal_sessions",
    "injury_periods",
    "activities_load",
    "recovery",
    "exercise_regions",
)


@dataclass
class FeatureInputs:
    daily: pd.DataFrame
    activities: pd.DataFrame
    fit_files: pd.DataFrame
    records: pd.DataFrame
    mf_workouts: pd.DataFrame
    mf_sets: pd.DataFrame
    journal_morning: pd.DataFrame
    journal_sessions: pd.DataFrame
    injury_periods: pd.DataFrame
    period_issues: list[dict] = field(default_factory=list)
    # Date → newest daily-summary fetch (naive UTC), to withhold scores on partial days (D41).
    summary_fetched: pd.Series | None = None
    # The exercise list (D50) and one weight per date; no list: tonnage as logged, no split.
    exercises: pd.DataFrame | None = None
    daily_body_weight: pd.DataFrame | None = None
    # The app's strength log (strength_log.parquet) and the recorded switch date (M15, D103):
    # from that date the log is the set source on the dates it has. No switch: not read.
    strength_log: pd.DataFrame | None = None
    strength_from: pd.Timestamp | None = None
    # The office micro-sessions (D109): micro_sessions.parquet, read from the same date.
    micro_sessions: pd.DataFrame | None = None


@dataclass
class FeatureTables:
    session_load: pd.DataFrame
    daily_load: pd.DataFrame
    daily_flags: pd.DataFrame
    recovery_baseline: pd.DataFrame
    daily_recovery: pd.DataFrame
    issues: list[dict]


def unknown_type_issues(activities: pd.DataFrame, config: LoadConfig) -> list[dict]:
    types = activities["activity_type"].dropna()
    unknown = types[~types.map(config.is_known).astype(bool)].value_counts().sort_index()
    return [
        _issue(
            "activities_load",
            "unknown_activity_type",
            activity_type,
            "activity_type",
            int(count),
            "counted as `other`; add it to [load.sport_groups] in config.toml if it belongs "
            "elsewhere",
        )
        for activity_type, count in unknown.items()
    ]


def build_features(
    inputs: FeatureInputs, config: LoadConfig, recovery: RecoveryConfig | None = None
) -> FeatureTables:
    sessions, issues = build_session_load(
        inputs.activities,
        inputs.fit_files,
        inputs.records,
        inputs.daily,
        inputs.mf_workouts,
        inputs.mf_sets,
        inputs.journal_sessions,
        config,
        inputs.exercises,
        inputs.daily_body_weight,
        inputs.strength_log,
        inputs.strength_from,
        inputs.micro_sessions,
    )
    daily_load = build_daily_load(sessions, inputs.daily)
    flags = build_daily_flags(
        pd.DatetimeIndex(daily_load["date"]), inputs.journal_morning, inputs.injury_periods
    )
    baseline, daily_recovery, recovery_issues = build_recovery(
        inputs.daily,
        daily_load,
        flags,
        inputs.journal_morning,
        inputs.fit_files,
        recovery or RecoveryConfig(),
        inputs.summary_fetched,
    )
    issues = (
        unknown_type_issues(inputs.activities, config)
        + issues
        + inputs.period_issues
        + recovery_issues
    )
    return FeatureTables(sessions, daily_load, flags, baseline, daily_recovery, issues)
