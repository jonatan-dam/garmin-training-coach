"""Rebuild processed outputs from raw data, and summarize coverage."""

from __future__ import annotations

import time
from dataclasses import dataclass

import pandas as pd

from coach.analysis.deviations import recovery_summary, render_recovery
from coach.analysis.nutrition_review import (
    export_text,
    food_recovery_review,
    render_review,
)
from coach.config import Settings
from coach.features.build import (
    FEATURE_REPORT_TABLES,
    FEATURE_TABLE_FILES,
    FeatureInputs,
    FeatureTables,
    build_features,
)
from coach.features.exercises import (
    merge_reviewed,
    read_exercise_list,
    suggest,
    write_exercise_list,
)
from coach.features.flags import read_injury_periods
from coach.features.nutrition import NUTRITION_FEATURES_VERSION, build_nutrition_features
from coach.features.weight import build_weight_features
from coach.ingest.garmin_api import SOURCE as GARMIN_SOURCE
from coach.ingest.macrofactor import (
    CUSTOM_EXERCISES_SHEET,
    EXERCISE_VOLUME_SHEET,
    FOOD_LOG,
    MUSCLE_VOLUME_SHEET,
    WORKOUTS,
)
from coach.journal.store import JournalStore
from coach.journal.transform import build_morning, build_sessions
from coach.storage.catalog import Catalog
from coach.storage.parquet_io import read_parquet, write_parquet
from coach.storage.raw_store import RawStore
from coach.transform.build import (
    FitTables,
    build_activities,
    build_activity_workouts,
    build_daily_wellness,
    build_fit_tables,
)
from coach.transform.coverage import build_coverage
from coach.transform.fit_cache import FitCache
from coach.transform.macrofactor import SET_COLUMNS as MF_SET_COLUMNS
from coach.transform.macrofactor import (
    WORKOUT_COLUMNS,
    MacroFactorTables,
    _empty,
    build_export_changes,
    build_macrofactor,
    build_workouts,
    latest_export,
    read_exercise_sheets,
)
from coach.transform.weight import build_body_weight, build_daily_body_weight, build_garmin_weight
from coach.validate.checks import (
    validate_body_weight,
    validate_mf_workouts,
    validate_nutrition,
    validation_report,
)

REPORT_NAME = "validation_report.parquet"
COVERAGE_NAME = "coverage.parquet"
ACTIVITY_WORKOUTS_NAME = "activity_workouts.parquet"
FIT_TABLE_FILES = {
    "files": "fit_files.parquet",
    "records": "activity_records.parquet",
    "laps": "activity_laps.parquet",
    "sets": "strength_sets.parquet",
}
MACROFACTOR_TABLE_FILES = {
    "daily_nutrition": "daily_nutrition.parquet",
    "workouts": "mf_workouts.parquet",
    "sets": "mf_sets.parquet",
    "muscle_sets": "mf_muscle_sets.parquet",
}
# M10: built by `coach rebuild` only; `coach journal sync` needs none of them.
NUTRITION_TABLE_FILES = {
    "nutrition_features": "nutrition_features.parquet",
    "weight_features": "weight_features.parquet",
    "export_changes": "nutrition_export_changes.parquet",
}


@dataclass
class RebuildResult:
    daily_wellness: pd.DataFrame
    activities: pd.DataFrame
    fit: FitTables
    report: pd.DataFrame
    coverage: pd.DataFrame
    macrofactor: MacroFactorTables
    body_weight: pd.DataFrame
    daily_body_weight: pd.DataFrame
    features: FeatureTables
    seconds: float
    fit_decoded: int  # stored FIT objects decoded in this rebuild (the rest came from the cache)
    fit_cached: int
    activity_workouts: pd.DataFrame | None = None  # the workout done per activity (M9)
    referee_rows: int | None = None  # card dates in referee.parquet; None without a record
    nutrition_features: pd.DataFrame | None = None  # M10
    weight_features: pd.DataFrame | None = None
    export_changes: pd.DataFrame | None = None


def rebuild(settings: Settings, catalog: Catalog) -> RebuildResult:
    started = time.perf_counter()
    store = RawStore(settings.raw_dir)
    daily = build_daily_wellness(store, catalog)
    activities = build_activities(store, catalog)
    workouts_done = build_activity_workouts(store, catalog)
    cache = FitCache(settings.fit_cache_dir)
    fit = build_fit_tables(store, catalog, activities, cache)
    mf = build_macrofactor(store, catalog)
    body_weight = build_body_weight(mf.scale_weight, build_garmin_weight(store, catalog))
    daily_weight = build_daily_body_weight(body_weight)
    nutrition_features = build_nutrition_features(mf.daily_nutrition)
    weight_features = build_weight_features(daily_weight)
    export_changes = build_export_changes(store, catalog, mf.daily_nutrition)
    morning, sessions, strength, micro = _journal_tables(settings)
    periods, period_issues = read_injury_periods(settings.injury_periods_path)
    exercises, exercise_file_issues = read_exercise_list(settings.exercise_regions_path)
    inputs = FeatureInputs(
        daily,
        activities,
        fit.files,
        fit.records,
        mf.workouts,
        mf.sets,
        morning,
        sessions,
        periods,
        period_issues + exercise_file_issues,
        summary_fetch_times(catalog),
        exercises,
        daily_weight,
        strength,
        strength_switch(settings),
        micro,
    )
    features = build_features(inputs, settings.load, settings.recovery)
    extra = (
        mf.issues
        + validate_nutrition(mf.daily_nutrition)
        + validate_mf_workouts(mf.workouts, mf.sets)
        + validate_body_weight(body_weight)
        + features.issues
    )
    report = validation_report(daily, activities, fit.files, fit.records, extra)
    coverage = build_coverage(daily, activities, fit.files)
    out = settings.processed_dir
    write_parquet(daily, out / "daily_wellness.parquet")
    write_parquet(activities, out / "activities.parquet")
    write_parquet(workouts_done, out / ACTIVITY_WORKOUTS_NAME)
    for attribute, filename in FIT_TABLE_FILES.items():
        write_parquet(getattr(fit, attribute), out / filename)
    for attribute, filename in MACROFACTOR_TABLE_FILES.items():
        write_parquet(getattr(mf, attribute), out / filename)
    write_parquet(body_weight, out / "body_weight.parquet")
    write_parquet(daily_weight, out / "daily_body_weight.parquet")
    write_parquet(nutrition_features, out / NUTRITION_TABLE_FILES["nutrition_features"])
    write_parquet(weight_features, out / NUTRITION_TABLE_FILES["weight_features"])
    write_parquet(export_changes, out / NUTRITION_TABLE_FILES["export_changes"])
    _write_features(features, out)
    write_parquet(report, out / REPORT_NAME)
    write_parquet(coverage, out / COVERAGE_NAME)
    referee_rows = export_referee(settings)
    seconds = time.perf_counter() - started
    return RebuildResult(
        daily,
        activities,
        fit,
        report,
        coverage,
        mf,
        body_weight,
        daily_weight,
        features,
        seconds,
        cache.misses,
        cache.hits,
        workouts_done,
        referee_rows,
        nutrition_features,
        weight_features,
        export_changes,
    )


REFEREE_NAME = "referee.parquet"


def export_referee(settings: Settings) -> int | None:
    """`referee.parquet` from the referee's record (M9, D62): one row per card date. It reads the
    record and never makes a card. None when no card was ever made."""
    if not settings.referee_db_path.exists():
        return None
    from coach.recommend.store import RefereeStore, referee_table

    with RefereeStore(settings.referee_db_path) as store:
        table = referee_table(store)
    write_parquet(table, settings.processed_dir / REFEREE_NAME)
    return len(table)


def rebuild_message(result: RebuildResult) -> str:
    return (
        f"Rebuilt in {result.seconds:.1f} s: {len(result.daily_wellness)} days, "
        f"{len(result.activities)} activities, {len(result.fit.files)} FIT files "
        f"({result.fit_decoded + result.fit_cached} stored objects: "
        f"{result.fit_decoded} decoded, {result.fit_cached} from cache), "
        f"{len(result.fit.sets)} strength sets, "
        f"{len(result.macrofactor.daily_nutrition)} nutrition days, "
        f"{len(result.macrofactor.workouts)} MacroFactor workouts, "
        f"{len(result.body_weight)} weigh-ins, {len(result.features.session_load)} load "
        f"sessions, {len(result.report)} validation issues."
    )


def _journal_tables(
    settings: Settings,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Journal tables from journal.sqlite, read-only: the morning and session entries, the
    strength log and the micro-sessions; empty tables if there is no journal."""
    entries = []
    if settings.journal_db_path.exists():
        with JournalStore(settings.journal_db_path) as journal:
            entries = journal.entries()
    return (
        build_morning(entries),
        build_sessions(entries),
        strength_log(entries),
        micro_sessions(entries, settings),
    )


def strength_switch(settings: Settings) -> pd.Timestamp | None:
    """The strength planner's recorded switch date (D106): from it the app's log is the
    strength-set source (D103). None before the switch."""
    from coach.strength.service import recorded_switch

    day = recorded_switch(settings.strength_db_path)
    return None if day is None else pd.Timestamp(day)


def summary_fetch_times(catalog: Catalog) -> pd.Series:
    """Date → newest successful daily-summary fetch covering it (naive UTC)."""
    newest: dict[pd.Timestamp, pd.Timestamp] = {}
    for fetch in catalog.fetches(GARMIN_SOURCE, "daily_summaries"):  # oldest first
        if fetch.http_status != 200:
            continue
        fetched = pd.Timestamp(fetch.fetched_at)
        fetched = fetched.tz_convert(None) if fetched.tz is not None else fetched
        for day in pd.date_range(fetch.params["from"], fetch.params["to"], freq="D"):
            newest[day] = fetched
    return pd.Series(newest, dtype="datetime64[us]").sort_index()


def _write_features(features: FeatureTables, out) -> None:
    for attribute, filename in FEATURE_TABLE_FILES.items():
        write_parquet(getattr(features, attribute), out / filename)


def rebuild_features(settings: Settings) -> FeatureTables | None:
    """Rebuild only the M6 tables from processed Parquet (after a journal sync); their rows
    in the validation report are replaced. None if nothing was rebuilt yet."""
    out = settings.processed_dir
    needed = ["daily_wellness.parquet", "activities.parquet", REPORT_NAME]
    needed += [FIT_TABLE_FILES["files"], FIT_TABLE_FILES["records"]]
    if not all((out / name).exists() for name in needed):
        return None
    workouts = _read_optional(settings, MACROFACTOR_TABLE_FILES["workouts"])
    sets = _read_optional(settings, MACROFACTOR_TABLE_FILES["sets"])
    if workouts is None or sets is None:
        workouts, sets = _empty(WORKOUT_COLUMNS), _empty(MF_SET_COLUMNS)
    morning, sessions, strength, micro = _journal_tables(settings)
    periods, period_issues = read_injury_periods(settings.injury_periods_path)
    exercises, exercise_file_issues = read_exercise_list(settings.exercise_regions_path)
    with Catalog(settings.catalog_path) as catalog:
        fetched = summary_fetch_times(catalog)
    inputs = FeatureInputs(
        read_parquet(out / "daily_wellness.parquet"),
        read_parquet(out / "activities.parquet"),
        read_parquet(out / FIT_TABLE_FILES["files"]),
        read_parquet(out / FIT_TABLE_FILES["records"]),
        workouts,
        sets,
        morning,
        sessions,
        periods,
        period_issues + exercise_file_issues,
        fetched,
        exercises,
        _read_optional(settings, "daily_body_weight.parquet"),
        strength,
        strength_switch(settings),
        micro,
    )
    features = build_features(inputs, settings.load, settings.recovery)
    _write_features(features, out)
    report = read_parquet(out / REPORT_NAME)
    kept = report[~report["table"].isin(FEATURE_REPORT_TABLES)]
    new = pd.DataFrame(features.issues, columns=list(report.columns)).astype("string")
    write_parquet(pd.concat([kept, new], ignore_index=True), out / REPORT_NAME)
    return features


@dataclass
class ExerciseListResult:
    total: int
    placed: int  # region from MacroFactor's muscles or a custom exercise's stated muscles
    from_name: int  # region from the name rules
    unplaced: int
    calisthenics: int
    reviewed: int


def update_exercise_list(settings: Settings, catalog: Catalog) -> ExerciseListResult | None:
    """Create or refresh `exercise_regions.csv` from the latest exports; reviewed rows stay.
    None if no workout log was imported yet."""
    store = RawStore(settings.raw_dir)
    log = latest_export(store, catalog, WORKOUTS)
    if log is None:
        return None
    _workouts, sets, _issues = build_workouts(log.data, log.export_ts)
    food = latest_export(store, catalog, FOOD_LOG)
    sheets = read_exercise_sheets(food.data) if food else {}
    weight = _read_optional(settings, "daily_body_weight.parquet")
    existing, _file_issues = read_exercise_list(settings.exercise_regions_path)
    suggested = suggest(
        sets,
        sheets.get(EXERCISE_VOLUME_SHEET),
        sheets.get(MUSCLE_VOLUME_SHEET),
        sheets.get(CUSTOM_EXERCISES_SHEET),
        weight,
    )
    table = merge_reviewed(suggested, existing)
    write_exercise_list(table, settings.exercise_regions_path)
    return ExerciseListResult(
        total=len(table),
        placed=int(table["basis"].isin(["custom", "muscles"]).sum()),
        from_name=int((table["basis"] == "name").sum()),
        unplaced=int(table["region"].isna().sum()),
        calisthenics=int(table["calisthenics"].sum()),
        reviewed=int(table["reviewed"].sum()),
    )


def rebuild_journal(settings: Settings) -> tuple[pd.DataFrame, pd.DataFrame] | None:
    """Journal tables from journal.sqlite; None if no journal entries were ever synced."""
    if not settings.journal_db_path.exists():
        return None
    with JournalStore(settings.journal_db_path) as journal:
        entries = journal.entries()
    morning, sessions = build_morning(entries), build_sessions(entries)
    write_parquet(morning, settings.processed_dir / "journal_morning.parquet")
    write_parquet(sessions, settings.processed_dir / "journal_sessions.parquet")
    write_parquet(strength_log(entries), settings.processed_dir / STRENGTH_LOG_NAME)
    write_parquet(micro_sessions(entries, settings), settings.processed_dir / MICRO_SESSIONS_NAME)
    return morning, sessions


STRENGTH_LOG_NAME = "strength_log.parquet"
MICRO_SESSIONS_NAME = "micro_sessions.parquet"


def strength_log(entries) -> pd.DataFrame:
    """`strength_log.parquet` (M15, D103): one row per set of the strength sessions logged on
    the phone, main sessions then micro-sessions (D109). Entries that fail the checks are left
    out."""
    from coach.strength.log import log_table, micro_from_entries, sessions_from_entries

    found, _invalid = sessions_from_entries(entries)
    return log_table(found, micro_from_entries(entries))


def micro_sessions(entries, settings: Settings) -> pd.DataFrame:
    """`micro_sessions.parquet` (D109): one row per office micro-session, with the minutes its
    load estimate uses (the timing model is the strength settings')."""
    from coach.strength.log import micro_from_entries
    from coach.strength.micro import micro_sessions_table

    return micro_sessions_table(micro_from_entries(entries), settings.strength.settings)


def _journal_summary(settings: Settings) -> list[str]:
    path = settings.processed_dir / "journal_morning.parquet"
    if not path.exists():
        return ["journal: no entries synced yet (`coach journal sync`)"]
    lines = []
    for name in ("journal_morning", "journal_sessions"):
        df = read_parquet(settings.processed_dir / f"{name}.parquet")
        span = (
            f"dates {df['entry_date'].min().date()} .. {df['entry_date'].max().date()}"
            if len(df)
            else "no entries"
        )
        lines.append(f"{name}: {len(df)} entries, {span}")
    return lines


def _activity_coverage(settings: Settings, activities: pd.DataFrame) -> list[str]:
    fit_path = settings.processed_dir / FIT_TABLE_FILES["files"]
    if "has_details" not in activities or not fit_path.exists():
        return ["  details and FIT files: not built yet (run `coach rebuild`)"]
    files = read_parquet(fit_path)
    sets = read_parquet(settings.processed_dir / FIT_TABLE_FILES["sets"])
    total = len(activities)
    with_details = int(activities["has_details"].fillna(False).sum())
    with_fit = int(activities["activity_id"].isin(files["activity_id"].dropna()).sum())
    with_rpe = int(activities["self_eval_rpe_raw"].notna().sum())
    unlinked = int(files["activity_id"].isna().sum())
    return [
        f"  with details {with_details}/{total}, with FIT file {with_fit}/{total}, "
        f"with watch RPE {with_rpe}/{total}",
        f"fit_files: {len(files)} ({(files['origin'] == 'local').sum()} from local import, "
        f"{unlinked} not linked to an activity)",
        f"strength_sets: {len(sets)} sets in {sets['fit_sha256'].nunique()} activities",
    ]


def _yearly_coverage(settings: Settings) -> list[str]:
    path = settings.processed_dir / COVERAGE_NAME
    if not path.exists():
        return []
    coverage = read_parquet(path)
    lines = [
        "coverage per year (days: requested / summary / sleep / HRV; "
        "activities: total / details / FIT / watch RPE):"
    ]
    for row in coverage.itertuples():
        lines.append(
            f"  {row.year}  days {row.days_requested:>3} / {row.days_daily_summary:>3} / "
            f"{row.days_sleep:>3} / {row.days_hrv:>3}   activities {row.activities:>4} / "
            f"{row.with_details:>4} / {row.with_fit:>4} / {row.with_watch_rpe:>4}"
        )
        if not pd.isna(row.devices):
            lines.append(f"        devices: {row.devices}")
    return lines


def _read_optional(settings: Settings, filename: str) -> pd.DataFrame | None:
    path = settings.processed_dir / filename
    return read_parquet(path) if path.exists() else None


def _nutrition_summary(settings: Settings) -> list[str]:
    daily = _read_optional(settings, MACROFACTOR_TABLE_FILES["daily_nutrition"])
    if daily is None or daily.empty:
        return ["daily_nutrition: no MacroFactor food log imported (`coach import-macrofactor`)"]
    lines = [
        f"daily_nutrition: {len(daily)} days, {daily['date'].min().date()} .. "
        f"{daily['date'].max().date()} (export {daily['export_ts'].iloc[0]})",
        "  year  complete partial fasting missing   macros complete (of days with intake)",
    ]
    statuses = ("complete", "partial", "fasting", "missing")
    for year, days in daily.groupby(daily["date"].dt.year):
        counts = days["log_status"].value_counts()
        known = days["macros_complete"].dropna()
        share = f"{known.mean():.0%} of {len(known)}" if len(known) else "-"
        lines.append(
            f"  {year}  " + " ".join(f"{counts.get(s, 0):>7}" for s in statuses) + f"   {share}"
        )
    return lines


def _weight_summary(settings: Settings) -> list[str]:
    weights = _read_optional(settings, "body_weight.parquet")
    if weights is None or weights.empty:
        return ["body_weight: no weigh-ins"]
    lines = ["body_weight: weigh-ins per year (macrofactor / garmin)"]
    counts = weights.groupby([weights["date"].dt.year, "source"]).size().unstack(fill_value=0)
    for year, row in counts.iterrows():
        lines.append(f"  {year}  {row.get('macrofactor', 0):>5} / {row.get('garmin', 0):>5}")
    return lines


def _nutrition_features_summary(settings: Settings) -> list[str]:
    """M10: feature coverage and alcohol days per year, and what the newest export changed."""
    features = _read_optional(settings, NUTRITION_TABLE_FILES["nutrition_features"])
    weights = _read_optional(settings, NUTRITION_TABLE_FILES["weight_features"])
    changes = _read_optional(settings, NUTRITION_TABLE_FILES["export_changes"])
    if features is None or weights is None or changes is None:
        return ["nutrition_features: not built yet (run `coach rebuild`)"]
    lines = []
    if features.empty:
        lines.append("nutrition_features: no food log imported")
    else:
        lines += [
            f"nutrition_features (version {NUTRITION_FEATURES_VERSION}): dates with a value",
            "  year   days  kcal_7d  kcal_28d  kcal_7d_vs_28d  protein_28d  alcohol logged",
        ]
        for year, part in features.groupby(features["date"].dt.year):
            counts = [part[c].notna().sum() for c in ("kcal_7d", "kcal_28d", "kcal_7d_vs_28d")]
            alcohol = int(part["alcohol_day"].fillna(False).astype(bool).sum())
            lines.append(
                f"  {year}  {len(part):>5}  {counts[0]:>7}  {counts[1]:>8}  {counts[2]:>14}  "
                f"{part['protein_28d'].notna().sum():>11}  {alcohol:>14}"
            )
    if weights.empty:
        lines.append("weight_features: no weigh-ins")
    else:
        lines.append("weight_features: dates with a value (weight_7d / weight_change_28d)")
        for year, part in weights.groupby(weights["date"].dt.year):
            lines.append(
                f"  {year}  {len(part):>5} days: {part['weight_7d'].notna().sum():>5} / "
                f"{part['weight_change_28d'].notna().sum():>5}"
            )
    if len(changes):
        lines.append(f"nutrition_export_changes: {export_text(changes)}")
    return lines


def nutrition_review_report(settings: Settings, start=None, end=None) -> str:
    """`coach nutrition review` (M10, D69): read-only, from the processed tables."""
    review = food_recovery_review(
        _read_optional(settings, MACROFACTOR_TABLE_FILES["daily_nutrition"]),
        _read_optional(settings, FEATURE_TABLE_FILES["recovery_baseline"]),
        _read_optional(settings, FEATURE_TABLE_FILES["daily_load"]),
        _read_optional(settings, NUTRITION_TABLE_FILES["export_changes"]),
        settings.recovery.baseline_days,
        start,
        end,
    )
    return render_review(review)


def _strength_summary(settings: Settings, activities: pd.DataFrame) -> list[str]:
    workouts = _read_optional(settings, MACROFACTOR_TABLE_FILES["workouts"])
    if workouts is None or workouts.empty:
        return ["mf_workouts: no MacroFactor workout log imported (`coach import-macrofactor`)"]
    sets = _read_optional(settings, MACROFACTOR_TABLE_FILES["sets"])
    mf_days = set(workouts["date"])
    first, last = min(mf_days), max(mf_days)
    strength = activities[activities["activity_type"] == "strength_training"]
    garmin_days = {day for day in strength["start_local"].dt.normalize() if first <= day <= last}
    lines = [
        f"mf_workouts: {len(workouts)} workouts, {len(sets)} sets, "
        f"{first.date()} .. {last.date()} (export {workouts['export_ts'].iloc[0]})",
        "  year  MacroFactor days  with Garmin strength  MacroFactor only  Garmin only",
    ]
    for year in sorted({day.year for day in mf_days | garmin_days}):
        mf = {d for d in mf_days if d.year == year}
        gc = {d for d in garmin_days if d.year == year}
        lines.append(
            f"  {year}  {len(mf):>16}  {len(mf & gc):>20}  {len(mf - gc):>16}  {len(gc - mf):>11}"
        )
    return lines


def _rank_correlation(x: pd.Series, y: pd.Series) -> float:
    """Spearman rank correlation (Pearson on ranks; no scipy needed)."""
    return float(x.rank().corr(y.rank()))


def _load_summary(settings: Settings) -> list[str]:
    sessions = _read_optional(settings, FEATURE_TABLE_FILES["session_load"])
    daily = _read_optional(settings, FEATURE_TABLE_FILES["daily_load"])
    if sessions is None or sessions.empty:
        return ["session_load: no sessions (run `coach rebuild`)"]
    year = sessions["date"].dt.year
    era = sessions["device_era"].fillna("none")
    lines = [
        f"session_load: {len(sessions)} sessions; load coverage per year and era "
        "(sessions / TRIMP / sRPE / Garmin load):"
    ]
    counts = sessions.groupby([year, era]).agg(
        n=("session_id", "size"),
        trimp=("trimp", "count"),
        srpe=("srpe", "count"),
        garmin=("garmin_training_load", "count"),
    )
    for (y, e), row in counts.iterrows():
        lines.append(f"  {y}  {e:9} {row.n:>5} / {row.trimp:>5} / {row.srpe:>5} / {row.garmin:>5}")
    if daily is not None and len(daily):
        share = daily.groupby(daily["date"].dt.year)["watch_day"].mean()
        lines.append(
            "  watch days (share of dates): " + ", ".join(f"{y} {v:.0%}" for y, v in share.items())
        )
    groups = pd.crosstab(year, sessions["sport_group"])
    lines.append("sessions per sport group and year:")
    lines.append("  year  " + " ".join(f"{g:>9}" for g in groups.columns))
    for y, row in groups.iterrows():
        lines.append(f"  {y}  " + " ".join(f"{v:>9}" for v in row))
    match = sessions["strength_match"].value_counts()
    lines.append(
        "strength matching (D32, sessions): "
        + ", ".join(f"{k} {match.get(k, 0)}" for k in ("matched", "mf_only", "garmin_only"))
        + f", ambiguous {match.get('ambiguous', 0)}"
        + (f", log_only {match['log_only']}" if match.get("log_only") else "")
    )
    fenix = sessions[sessions["device_era"] == "fenix"].dropna(
        subset=["trimp", "garmin_training_load"]
    )
    parts = [
        f"{g} {_rank_correlation(x['trimp'], x['garmin_training_load']):.2f} (n={len(x)})"
        for g, x in fenix.groupby("sport_group")
        if len(x) >= 5
    ]
    lines.append(
        "TRIMP vs Garmin training load, Fenix era, rank correlation: "
        + (", ".join(parts) if parts else "too few sessions")
    )
    report = _read_optional(settings, REPORT_NAME)
    unknown = report[report["check"] == "unknown_activity_type"] if report is not None else []
    if len(unknown):
        lines.append(
            "unknown activity types (counted as other): "
            + ", ".join(f"{r.key} ({r.value})" for r in unknown.itertuples())
        )
    return lines


def recovery_report(settings: Settings, days: int = 7) -> str:
    baseline = _read_optional(settings, FEATURE_TABLE_FILES["recovery_baseline"])
    daily = _read_optional(settings, FEATURE_TABLE_FILES["daily_recovery"])
    if baseline is None or daily is None:
        return "No recovery data yet. Run `coach rebuild`."
    return render_recovery(baseline, daily, days)


def summarize(settings: Settings) -> str:
    lines = []
    daily_path = settings.processed_dir / "daily_wellness.parquet"
    activities_path = settings.processed_dir / "activities.parquet"
    if not daily_path.exists():
        lines.append("No processed data yet. Run `coach fetch` (or `coach rebuild`).")
        return "\n".join(lines + _journal_summary(settings))

    daily = read_parquet(daily_path)
    lines.append(f"daily_wellness: {len(daily)} days")
    if len(daily):
        first, last = daily["calendar_date"].min().date(), daily["calendar_date"].max().date()
        lines.append(f"  dates {first} .. {last}")
        lines.append(f"  {'column':32} {'days with data':>14}  first date")
        for column in daily.columns.drop("calendar_date"):
            present = daily[daily[column].notna()]
            first_seen = present["calendar_date"].min().date() if len(present) else "-"
            lines.append(f"  {column:32} {len(present):>14}  {first_seen}")

    activities = read_parquet(activities_path)
    lines.append(f"activities: {len(activities)}")
    if len(activities):
        lines.append(
            f"  start {activities['start_utc'].min()} .. {activities['start_utc'].max()} (UTC)"
        )
        for activity_type, count in activities["activity_type"].value_counts().items():
            lines.append(f"  {activity_type:32} {count:>6}")
        lines += _activity_coverage(settings, activities)
    lines += _yearly_coverage(settings)
    lines += _nutrition_summary(settings)
    lines += _weight_summary(settings)
    lines += _nutrition_features_summary(settings)
    lines += _strength_summary(settings, activities)
    lines += _load_summary(settings)
    lines += recovery_summary(
        _read_optional(settings, FEATURE_TABLE_FILES["recovery_baseline"]),
        _read_optional(settings, FEATURE_TABLE_FILES["daily_recovery"]),
        daily,
    )

    report = read_parquet(settings.processed_dir / REPORT_NAME)
    lines.append("validation report:")
    if len(report):
        for check, count in report["check"].value_counts().sort_index().items():
            lines.append(f"  {check:32} {count:>6}")
        lines.append(f"  full report: {settings.processed_dir / REPORT_NAME}")
    else:
        lines.append("  no issues")
    return "\n".join(lines + _journal_summary(settings))
