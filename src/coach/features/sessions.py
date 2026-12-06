"""``session_load``: one row per training session (scope items 2–6 of M6).

Sessions are every Garmin activity plus every MacroFactor workout not matched to a Garmin
strength activity (D32). Loads: TRIMP and HR zones (D35), session RPE × minutes (never
imputed), Garmin training load (Fenix era, comparison only), MacroFactor volume (D33).

From the strength planner's switch (M15, D103) the app's strength log is the set source on the
dates it has: its sessions replace MacroFactor's workouts there and match Garmin's strength
activities by time (D109), and a session the watch did not record is a `log_only` session.

An office micro-session (D109) is a session too (`micro_session`), from the app's log alone: its
load is an estimate (`load_estimate`: its minutes times `[load] micro_load_per_min`), never
written into the measured TRIMP. A watch activity at its time is matched to it, and its TRIMP
counts instead. Micro-sessions never make a date ambiguous and are never flagged as missing.
"""

from __future__ import annotations

import re

import pandas as pd

from coach.features.config import RUN_ALL_MEMBERS, STRENGTH_TYPE, LoadConfig, device_era
from coach.features.exercises import exercise_issues
from coach.features.strength import (
    LOG_SOURCE,
    LOG_VOLUME_COLUMNS,
    MF_SOURCE,
    SESSION_VOLUME_COLUMNS,
    TONNAGE_SPLIT,
    log_sets,
    log_volume,
    match_log,
    match_micro,
    match_status,
    workout_volume,
)
from coach.features.trimp import ZONE_COLUMNS, activity_hr_load, hr_rest_by_date
from coach.validate.checks import _issue

SESSION_COLUMNS = {
    "session_id": "string",  # garmin:<activity_id>, mf:<date>:<workout_index> or log:<entry_id>
    "date": "datetime64[us]",  # local date
    "start_utc": "datetime64[us, UTC]",  # MacroFactor: null; log: its first tap, if timed
    "start_local": "datetime64[us]",
    "activity_id": "Int64",
    "sport_group": "string",
    "activity_type": "string",
    "device_era": "string",  # instinct / fenix / other, from the FIT product; else null
    "duration_s": "float64",
    "moving_duration_s": "float64",
    "distance_m": "float64",
    "elevation_gain_m": "float64",
    "hr_rest_bpm": "float64",
    "hr_rest_source": "string",
    "hr_coverage": "float64",
    "trimp": "float64",
    **{c: "float64" for c in ZONE_COLUMNS},
    "hr_above_max_s": "float64",
    "record_max_hr_bpm": "Int64",
    "srpe": "Int64",
    "srpe_source": "string",  # journal / watch / null
    "srpe_load": "float64",
    "journal_entry_id": "string",
    "garmin_training_load": "float64",
    # D32: matched / mf_only / garmin_only / ambiguous; log_only for a log session (D109)
    "strength_match": "string",
    "mf_matched": "boolean",
    "strength_source": "string",  # where the sets come from: macrofactor / log (D103)
    "log_entry_id": "string",  # the log session's journal entry
    "micro_session": "boolean",  # an office micro-session (D109), with or without the watch
    "load_estimate": "float64",  # a micro-session's estimated load (never in `trimp`)
    **dict.fromkeys(SESSION_VOLUME_COLUMNS, "float64"),
}
MICRO_KINDS_COUNTED = ("add", "move")  # micro items whose sets are working sets (D109)

# Journal session `sport` code → sport groups it can match. `other` covers the groups the
# journal has no option for.
JOURNAL_SPORT_GROUPS = {
    "run": set(RUN_ALL_MEMBERS),
    "trail_run": set(RUN_ALL_MEMBERS),
    "ride": {"ride"},
    "strength": {"strength"},
    "hike": {"walk_hike"},
    "other": {"other", "climb", "cardio"},
}
NOTE_TIME = re.compile(r"\b([01]?\d|2[0-3])[:.]([0-5]\d)\b")
NOTE_TIME_TOLERANCE = pd.Timedelta(hours=2)
MAX_HR_CHECK_BPM = 195


def _garmin_sessions(
    activities: pd.DataFrame,
    fit_files: pd.DataFrame,
    records: pd.DataFrame,
    hr_rest: pd.DataFrame,
    config: LoadConfig,
) -> pd.DataFrame:
    a = activities
    utc_date = a["start_utc"].dt.tz_localize(None).dt.normalize()
    date = a["start_local"].dt.normalize().fillna(utc_date)
    products = (
        fit_files.dropna(subset=["activity_id"])
        .sort_values(["activity_id", "fit_sha256"])
        .drop_duplicates("activity_id")
        .set_index("activity_id")["product"]
    )
    s = pd.DataFrame(
        {
            "session_id": "garmin:" + a["activity_id"].astype("string"),
            "date": date.astype("datetime64[us]"),
            "start_utc": a["start_utc"],
            "start_local": a["start_local"],
            "activity_id": a["activity_id"],
            "sport_group": a["activity_type"].map(config.group_of),
            "activity_type": a["activity_type"],
            "device_era": a["activity_id"].map(products).map(device_era),
            "duration_s": a["duration_s"],
            "moving_duration_s": a["moving_duration_s"],
            "distance_m": a["distance_m"],
            "elevation_gain_m": a["elevation_gain_m"],
            "watch_rpe": a["watch_rpe"] if "watch_rpe" in a else pd.NA,
            "garmin_training_load": a["garmin_training_load"],
        }
    )
    s = s.merge(hr_rest, on="date", how="left")
    s["hr_rest_source"] = s["hr_rest_source"].fillna("fallback")
    s["hr_rest_bpm"] = s["hr_rest_bpm"].fillna(config.hr_rest_fallback)
    rest = s.dropna(subset=["activity_id"]).set_index("activity_id")["hr_rest_bpm"]
    load = activity_hr_load(records, rest, config.hr_max)
    return s.merge(load, on="activity_id", how="left")


def _strength_matching(
    garmin: pd.DataFrame,
    volume: pd.DataFrame,
    logged: pd.DataFrame | None = None,
    since: pd.Timestamp | None = None,
    micro: pd.DataFrame | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, list[dict]]:
    """Garmin sessions with their match and volume added, the set-source sessions left
    unmatched, and issues. MacroFactor's workouts match by date (D32). `logged` (from
    log_volume) holds the log's sessions from the switch date `since`: on their dates they
    replace MacroFactor's workouts (D103) and match by time (D109). `micro` (from
    `_micro_frame`) holds the micro-sessions: each first claims the one activity at its time,
    and the rest go on as before (D109)."""
    issues: list[dict] = []
    pairs_micro: dict[int, str] = {}
    held = garmin.iloc[0:0]
    if micro is not None and len(micro):
        on_strength = (garmin["activity_type"] == STRENGTH_TYPE).fillna(False).astype(bool)
        pairs_micro = match_micro(garmin[on_strength], micro)
        if pairs_micro:
            ids = garmin["activity_id"].astype("Int64")
            claimed = ids.isin(list(pairs_micro)).fillna(False).astype(bool) & on_strength
            held, garmin = garmin[claimed], garmin[~claimed]
    if logged is None:
        logged = pd.DataFrame(columns=list(LOG_VOLUME_COLUMNS)).astype(LOG_VOLUME_COLUMNS)
    log_days = pd.DatetimeIndex(logged["date"].unique())
    first_mf, last_mf = (volume["date"].min(), volume["date"].max()) if len(volume) else (None,) * 2
    volume = volume[~volume["date"].isin(log_days)]
    is_strength = garmin["activity_type"] == STRENGTH_TYPE
    by_date = is_strength & ~garmin["date"].isin(log_days)
    g_counts = garmin[by_date].groupby("date").size()
    mf_counts = volume.groupby("date").size()
    dates = g_counts.index.union(mf_counts.index)
    status = pd.Series(
        [match_status(int(mf_counts.get(d, 0)), int(g_counts.get(d, 0))) for d in dates],
        index=dates,
        dtype="string",
    )
    garmin = garmin.copy()
    garmin["strength_match"] = garmin["date"].map(status).where(by_date).astype("string")
    garmin["mf_matched"] = (garmin["strength_match"] == "matched").where(is_strength)
    matched = volume[volume["date"].map(status) == "matched"].drop(columns="workout_index")
    vol_cols = list(SESSION_VOLUME_COLUMNS)
    garmin = garmin.merge(matched[["date", *vol_cols]].assign(_m=True), on="date", how="left")
    is_strength = (garmin["activity_type"] == STRENGTH_TYPE).to_numpy()
    keep = garmin["_m"].fillna(False).astype(bool).to_numpy() & is_strength
    for column in vol_cols:
        garmin[column] = garmin[column].where(keep)
    garmin = garmin.drop(columns="_m")
    source = pd.Series(pd.NA, index=garmin.index, dtype="string").mask(keep, MF_SOURCE)

    # The log's dates: by time, one session at a time (D109).
    on_log = pd.Series(is_strength & garmin["date"].isin(log_days).to_numpy(), garmin.index)
    entry_state, activity_state, pairs = match_log(garmin[on_log], logged)
    ids = garmin["activity_id"].where(on_log)
    state = ids.map(activity_state).astype("string")
    garmin["strength_match"] = garmin["strength_match"].mask(on_log, state)
    garmin["mf_matched"] = garmin["mf_matched"].mask(on_log, False)
    entry = ids.map(pairs).astype("string")
    by_entry = logged.set_index("entry_id")
    for column in vol_cols:
        found = entry.map(by_entry[column]).astype("float64")
        garmin[column] = garmin[column].mask(on_log, found)
    garmin["strength_source"] = source.mask(on_log & entry.notna(), LOG_SOURCE)
    garmin["log_entry_id"] = entry

    rest = volume[volume["date"].map(status).isin(["mf_only", "ambiguous"])].copy()
    rest_status = rest["date"].map(status)
    mf = pd.DataFrame(
        {
            "session_id": "mf:"
            + rest["date"].dt.strftime("%Y-%m-%d")
            + ":"
            + rest["workout_index"].astype("string"),
            "date": rest["date"],
            "sport_group": "strength",
            "activity_type": STRENGTH_TYPE,
            # Ambiguous dates: the Garmin sessions carry the time, so not counted twice.
            "duration_s": rest["mf_duration_s"].where(rest_status == "mf_only"),
            "hr_rest_source": pd.NA,
            "strength_match": rest_status,
            "mf_matched": False,
            "strength_source": MF_SOURCE,
            **{c: rest[c] for c in vol_cols},
        }
    )
    left = logged[logged["entry_id"].map(entry_state).isin(["log_only", "ambiguous"])]
    if len(left):
        left_status = left["entry_id"].map(entry_state).astype("string")
        log = pd.DataFrame(
            {
                "session_id": "log:" + left["entry_id"],
                "date": left["date"],
                "start_utc": left["first_utc"],
                "sport_group": "strength",
                "activity_type": STRENGTH_TYPE,
                # As for MacroFactor's: when ambiguous, the Garmin sessions carry the time.
                "duration_s": left["log_duration_s"].where(left_status == "log_only"),
                "hr_rest_source": pd.NA,
                "strength_match": left_status,
                "mf_matched": False,
                "strength_source": LOG_SOURCE,
                "log_entry_id": left["entry_id"],
                **{c: left[c] for c in vol_cols},
            }
        )
        mf = log if mf.empty else pd.concat([mf, log], ignore_index=True)

    last_log = logged["date"].max() if len(logged) else None
    for day, state in status.items():
        if state == "ambiguous":
            issues.append(
                _issue(
                    "session_load",
                    "ambiguous_strength_date",
                    day.date().isoformat(),
                    "date",
                    f"{int(mf_counts.get(day, 0))} MacroFactor / "
                    f"{int(g_counts.get(day, 0))} Garmin",
                    "several workouts or strength activities on one date; left unmatched (D32)",
                )
            )
        elif state == "garmin_only":
            if since is not None and last_log is not None and since <= day <= last_log:
                detail = (
                    "Garmin strength activity with no session in the app's strength log or "
                    "MacroFactor that date"
                )
            elif first_mf is not None and first_mf <= day <= last_mf:
                detail = "Garmin strength activity with no MacroFactor workout that date"
            else:
                continue
            issues.append(
                _issue(
                    "session_load",
                    "garmin_only_strength",
                    day.date().isoformat(),
                    "date",
                    int(g_counts.get(day, 0)),
                    detail,
                )
            )
    for day, day_log in logged.groupby("date", sort=True):
        acts = garmin[on_log & (garmin["date"] == day)]
        if (day_log["entry_id"].map(entry_state) == "ambiguous").any():
            issues.append(
                _issue(
                    "session_load",
                    "ambiguous_strength_time",
                    day.date().isoformat(),
                    "date",
                    f"{len(day_log)} log / {len(acts)} Garmin",
                    "log sessions and strength activities whose times do not pair one to one; "
                    "left unmatched (D109)",
                )
            )
        left_over = int((acts["strength_match"] == "garmin_only").sum())
        if left_over:
            issues.append(
                _issue(
                    "session_load",
                    "garmin_only_strength",
                    day.date().isoformat(),
                    "date",
                    left_over,
                    "Garmin strength activity with no session in the app's strength log at its "
                    "time",
                )
            )
    if micro is not None and len(micro):
        garmin, mf = _micro_sessions(garmin, mf, held, micro, pairs_micro)
    return garmin, mf, issues


def _micro_sessions(garmin, mf, held, micro, pairs):
    """The micro-sessions (D109): a claimed activity carries its micro-session's entry, volume
    and estimate (its TRIMP counts); the others are sessions of their own, from the log."""
    vol_cols = list(SESSION_VOLUME_COLUMNS)
    by_entry = micro.set_index("entry_id")
    if len(held):
        held = held.copy()
        entry = pd.Series(
            [pairs[int(a)] for a in held["activity_id"]], index=held.index, dtype="string"
        )
        held["strength_match"] = "matched"
        held["mf_matched"] = False
        held["strength_source"] = LOG_SOURCE
        held["log_entry_id"] = entry
        held["micro_session"] = True
        held["load_estimate"] = entry.map(by_entry["load_estimate"]).astype("float64")
        for column in vol_cols:
            held[column] = entry.map(by_entry[column]).astype("float64")
        garmin = pd.concat([garmin, held])
    left = micro[~micro["entry_id"].isin(list(pairs.values()))]
    if len(left):
        rows = pd.DataFrame(
            {
                "session_id": "log:" + left["entry_id"],
                "date": left["date"],
                "start_utc": left["first_utc"],
                "sport_group": "strength",
                "activity_type": STRENGTH_TYPE,
                "duration_s": left["minutes"] * 60.0,
                "hr_rest_source": pd.NA,
                "strength_match": "log_only",
                "mf_matched": False,
                "strength_source": LOG_SOURCE,
                "log_entry_id": left["entry_id"],
                "micro_session": True,
                "load_estimate": left["load_estimate"],
                **{c: left[c] for c in vol_cols},
            }
        )
        mf = rows if mf.empty else pd.concat([mf, rows], ignore_index=True)
    return garmin, mf


def _micro_frame(
    table: pd.DataFrame,
    rows: pd.DataFrame,
    exercises: pd.DataFrame | None,
    daily_weight: pd.DataFrame | None,
    rate: float,
) -> pd.DataFrame:
    """micro_sessions.parquet's rows with their estimate (minutes x rate) and the volume of
    their add and moved sets (D33's rules); a micro-session with none has 0 sets."""
    volume = log_volume(rows, exercises, daily_weight).set_index("entry_id")
    out = table[["entry_id", "date", "first_utc", "last_utc", "minutes"]].copy()
    out["load_estimate"] = out["minutes"].astype("float64") * rate
    split = set(TONNAGE_SPLIT.values())
    for column in SESSION_VOLUME_COLUMNS:
        found = out["entry_id"].map(volume[column]).astype("float64")
        if column not in split or exercises is not None:
            found = found.fillna(0.0)
        out[column] = found
    return out


def _note_time(notes) -> pd.Timedelta | None:
    if not isinstance(notes, str):
        return None
    found = NOTE_TIME.search(notes)
    if not found:
        return None
    return pd.Timedelta(hours=int(found.group(1)), minutes=int(found.group(2)))


def match_journal(sessions: pd.DataFrame, journal: pd.DataFrame) -> tuple[dict, list[dict]]:
    """session_id → (journal entry_id, session RPE), and issues for unmatched entries.

    Same date and sport: one entry and one session → matched. Several → each entry is
    matched by the start time in its notes (nearest start within 2 h, one-to-one); entries
    without a usable time are left unmatched and reported."""
    matches: dict[str, tuple[str, int]] = {}
    issues: list[dict] = []
    if journal.empty:
        return matches, issues
    keys = journal["sport"].map(lambda s: ",".join(sorted(JOURNAL_SPORT_GROUPS.get(s, ()))))
    for (day, key), entries in journal.assign(_groups=keys).groupby(["entry_date", "_groups"]):
        groups = key.split(",") if key else []
        candidates = sessions[(sessions["date"] == day) & sessions["sport_group"].isin(groups)]
        pairs: dict[str, str] = {}  # entry_id → session_id
        if len(entries) == 1 and len(candidates) == 1:
            pairs[entries["entry_id"].iloc[0]] = candidates["session_id"].iloc[0]
        elif len(candidates):
            proposed: dict[str, str] = {}
            for entry in entries.itertuples():
                offset = _note_time(entry.notes)
                if offset is None:
                    continue
                gaps = (candidates["start_local"] - (day + offset)).abs()
                if gaps.notna().any() and gaps.min() <= NOTE_TIME_TOLERANCE:
                    proposed[entry.entry_id] = candidates.loc[gaps.idxmin(), "session_id"]
            taken = pd.Series(list(proposed.values())).value_counts()
            pairs = {e: s for e, s in proposed.items() if taken[s] == 1}
        for entry in entries.itertuples():
            if entry.entry_id in pairs:
                matches[pairs[entry.entry_id]] = (entry.entry_id, entry.session_rpe)
                continue
            issues.append(
                _issue(
                    "journal_sessions",
                    "unmatched_journal_session",
                    entry.entry_id,
                    "sport",
                    entry.sport,
                    f"{day.date()}: {len(entries)} entries, {len(candidates)} sessions of that "
                    "sport; add the start time to notes if several",
                )
            )
    return matches, issues


def _hr_issues(sessions: pd.DataFrame, hr_max: float) -> list[dict]:
    issues = []
    for row in sessions[sessions["hr_above_max_s"].fillna(0) > 0].itertuples():
        issues.append(
            _issue(
                "session_load",
                "hr_above_max",
                row.session_id,
                "hr_above_max_s",
                round(row.hr_above_max_s),
                f"seconds above HR_max {hr_max:g} (clipped at HRr 1); max {row.record_max_hr_bpm}",
            )
        )
    for row in sessions[sessions["record_max_hr_bpm"].fillna(0) >= MAX_HR_CHECK_BPM].itertuples():
        issues.append(
            _issue(
                "session_load",
                "max_hr_195",
                row.session_id,
                "record_max_hr_bpm",
                row.record_max_hr_bpm,
                f"{row.sport_group} / {row.device_era}: real max or optical-sensor spike?",
            )
        )
    no_trimp = sessions["activity_id"].notna() & sessions["trimp"].isna()
    for row in sessions[no_trimp].itertuples():
        coverage = "no records" if pd.isna(row.hr_coverage) else f"{row.hr_coverage:.0%}"
        issues.append(
            _issue(
                "session_load",
                "no_trimp",
                row.session_id,
                "hr_coverage",
                coverage,
                f"{row.date.year} / {row.device_era}: too little heart rate for TRIMP",
            )
        )
    return issues


def build_session_load(
    activities: pd.DataFrame,
    fit_files: pd.DataFrame,
    records: pd.DataFrame,
    daily: pd.DataFrame,
    mf_workouts: pd.DataFrame,
    mf_sets: pd.DataFrame,
    journal_sessions: pd.DataFrame,
    config: LoadConfig,
    exercises: pd.DataFrame | None = None,
    daily_weight: pd.DataFrame | None = None,
    strength_log: pd.DataFrame | None = None,
    strength_from: pd.Timestamp | None = None,
    micro_sessions: pd.DataFrame | None = None,
) -> tuple[pd.DataFrame, list[dict]]:
    """`strength_log` (strength_log.parquet) is the set source from `strength_from`, the
    recorded switch date, on the dates it has (D103); without a switch it is not read. Its
    micro-sessions' sets (D109) count from the same date, with `micro_sessions`
    (micro_sessions.parquet) giving each micro-session's minutes."""
    hr_rest = hr_rest_by_date(daily, config.hr_rest_fallback)
    garmin = _garmin_sessions(activities, fit_files, records, hr_rest, config)
    volume = workout_volume(mf_workouts, mf_sets, exercises, daily_weight)
    logged, sets, micro = None, mf_sets, None
    if strength_log is not None and strength_from is not None:
        recent = strength_log[strength_log["date"] >= strength_from]
        is_micro = pd.Series(False, index=recent.index)
        counted = pd.Series(False, index=recent.index)
        if "entry_type" in recent:
            is_micro = recent["entry_type"].eq("micro").fillna(False).astype(bool)
            counted = recent["item_kind"].isin(MICRO_KINDS_COUNTED).fillna(False).astype(bool)
        logged = log_volume(recent[~is_micro], exercises, daily_weight)
        working = recent[~is_micro | counted]
        if len(working):
            columns = ["date", "exercise", "set_type", "reps"]
            sets = pd.concat([mf_sets[columns], log_sets(working)[columns]], ignore_index=True)
        if micro_sessions is not None and len(micro_sessions):
            table = micro_sessions[micro_sessions["date"] >= strength_from]
            rows = recent[is_micro & counted]
            micro = _micro_frame(table, rows, exercises, daily_weight, config.micro_load_per_min)
    garmin, mf, issues = _strength_matching(garmin, volume, logged, strength_from, micro)
    issues += exercise_issues(sets, exercises, daily_weight)
    sessions = pd.concat([garmin, mf.astype({"date": "datetime64[us]"})], ignore_index=True)
    if "micro_session" not in sessions:
        sessions["micro_session"] = False

    # A micro-session has no RPE entry (D109): the journal's sessions match the others.
    micro_rows = sessions["micro_session"].astype("boolean").fillna(False).astype(bool)
    matches, journal_issues = match_journal(sessions[~micro_rows], journal_sessions)
    journal_rpe = sessions["session_id"].map(lambda s: matches.get(s, (None, None))[1])
    sessions["journal_entry_id"] = sessions["session_id"].map(
        lambda s: matches.get(s, (None, None))[0]
    )
    watch = pd.to_numeric(sessions["watch_rpe"]).astype("Float64")
    journal_rpe = pd.to_numeric(journal_rpe).astype("Float64")
    sessions["srpe"] = journal_rpe.fillna(watch)
    source = pd.Series(pd.NA, index=sessions.index, dtype="string")
    source[watch.notna()] = "watch"
    source[journal_rpe.notna()] = "journal"
    sessions["srpe_source"] = source
    sessions["srpe_load"] = sessions["srpe"].astype("float64") * sessions["duration_s"] / 60.0
    issues += journal_issues + _hr_issues(sessions, config.hr_max)

    out = sessions.reindex(columns=list(SESSION_COLUMNS))
    out["micro_session"] = out["micro_session"].astype("boolean").fillna(False)
    out = out.astype(SESSION_COLUMNS)
    order = out.sort_values(["date", "start_utc", "session_id"], na_position="last", kind="stable")
    return order.reset_index(drop=True), issues
