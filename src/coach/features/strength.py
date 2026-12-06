"""Strength volume from MacroFactor sets (D33, D50) and the date matching to Garmin strength (D32).

D33: working sets are standard, failure, mini and myo sets (warm-ups excluded). A one-side
row (side L/R) counts as half a set, so an L+R pair is one set. Tonnage = Σ weight × reps over
working sets, both sides counted. Weight 0 (bodyweight, band) counts as a set with no tonnage.
Rows without reps (cardio: duration/distance) are not strength volume.

D50: with an exercise list, a lift marked calisthenics also counts body weight, and tonnage is
split by body region. Lower + upper + other + unmapped always equals `mf_tonnage_kg`.
`mf_tonnage_logged_kg` is always weight × reps as logged. Without a list, `mf_tonnage_kg` is as
logged and the split is null.

D103 (M15): from the strength planner's switch, the app's own log is the set source on the dates
it has, with the same rules: every logged set is a working set (warm-ups are not logged set by
set), one set covers both sides, and a set with no added load is a bodyweight set. The `mf_`
columns keep their names and hold the volume of whichever source the session has. A log session
matches a Garmin strength activity by time, not by date (D109 amends D32 for log sessions).

D109: an office micro-session (a log entry of type micro) is matched first, by its own times,
and only to an activity no other micro-session claims; whatever it does not claim goes on to
the main rules. So a micro-session never makes a date ambiguous, and one without a watch
activity is never flagged.
"""

from __future__ import annotations

from collections import Counter

import pandas as pd

from coach.features.config import WORKING_SET_TYPES
from coach.features.exercises import REGIONS, UNMAPPED, add_tonnage

TONNAGE_SPLIT = {name: f"mf_tonnage_{name}_kg" for name in (*REGIONS, UNMAPPED)}

VOLUME_COLUMNS = {
    "date": "datetime64[us]",
    "workout_index": "Int64",
    "mf_duration_s": "float64",
    "mf_working_sets": "float64",
    "mf_tonnage_kg": "float64",
    "mf_bodyweight_sets": "float64",
    "mf_tonnage_logged_kg": "float64",
    **{column: "float64" for column in TONNAGE_SPLIT.values()},
}
# The volume columns a session carries, in table order.
SESSION_VOLUME_COLUMNS = tuple(VOLUME_COLUMNS)[3:]

# The set sources (D103) and the time window that matches a log session to an activity (D109).
MF_SOURCE = "macrofactor"
LOG_SOURCE = "log"
LOG_MATCH_WINDOW = pd.Timedelta(minutes=15)

# One row per session of the app's strength log, as `workout_volume` gives a MacroFactor workout.
LOG_VOLUME_COLUMNS = {
    "entry_id": "string",
    "date": "datetime64[us]",
    "first_utc": "datetime64[us, UTC]",  # the first tap: the session's start, else its first set
    "last_utc": "datetime64[us, UTC]",  # the last set's tap
    "log_duration_s": "float64",  # last - first, when more than 0
    **dict.fromkeys(SESSION_VOLUME_COLUMNS, "float64"),
}


def _volume(
    base: pd.DataFrame,
    s: pd.DataFrame,
    keys: list[str],
    exercises: pd.DataFrame | None,
    daily_weight: pd.DataFrame | None,
) -> pd.DataFrame:
    """D33's volume of the working sets `s` (with `count`) and D50's split if `exercises`, one
    row per row of `base` on `keys`. A session with no working sets has volume 0, not unknown."""
    s = s.copy()
    s["logged"] = (s["weight_kg"].fillna(0.0) * s["reps"]).astype("float64")
    s["bodyweight"] = s["count"].where(s["weight_kg"] == 0, 0.0)
    if exercises is None:
        s = s.assign(tonnage=s["logged"], region=UNMAPPED)
    else:
        s = add_tonnage(s, exercises, daily_weight)
    volume = s.groupby(keys, as_index=False).agg(
        mf_working_sets=("count", "sum"),
        mf_tonnage_kg=("tonnage", "sum"),
        mf_bodyweight_sets=("bodyweight", "sum"),
        mf_tonnage_logged_kg=("logged", "sum"),
    )
    out = base.merge(volume, on=keys, how="left")
    for column in (
        "mf_working_sets",
        "mf_tonnage_kg",
        "mf_bodyweight_sets",
        "mf_tonnage_logged_kg",
    ):
        out[column] = out[column].fillna(0.0)
    if exercises is None or s.empty:
        fill = float("nan") if exercises is None else 0.0
        return out.assign(**dict.fromkeys(TONNAGE_SPLIT.values(), fill))
    split = s.pivot_table(index=keys, columns="region", values="tonnage", aggfunc="sum")
    split = split.reindex(columns=list(TONNAGE_SPLIT), fill_value=0.0).fillna(0.0)
    split = split.rename(columns=TONNAGE_SPLIT).reset_index()
    out = out.merge(split, on=keys, how="left")
    for column in TONNAGE_SPLIT.values():
        out[column] = out[column].fillna(0.0)
    return out


def workout_volume(
    workouts: pd.DataFrame,
    sets: pd.DataFrame,
    exercises: pd.DataFrame | None = None,
    daily_weight: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """One row per MacroFactor workout with its D33 volume, and D50's split if `exercises`."""
    keys = ["date", "workout_index"]
    base = workouts[keys + ["duration_s"]].rename(columns={"duration_s": "mf_duration_s"})
    if base.empty:
        return pd.DataFrame(columns=list(VOLUME_COLUMNS)).astype(VOLUME_COLUMNS)
    s = sets[sets["set_type"].isin(WORKING_SET_TYPES) & sets["reps"].notna()].copy()
    s["count"] = s["side"].isin(["L", "R"]).map({True: 0.5, False: 1.0}).astype("float64")
    out = _volume(base, s, keys, exercises, daily_weight)
    return out[list(VOLUME_COLUMNS)].astype(VOLUME_COLUMNS).sort_values(keys, ignore_index=True)


def log_sets(log: pd.DataFrame) -> pd.DataFrame:
    """The log's sets (strength_log.parquet) as MacroFactor's working sets for D33 and D50: every
    logged set counts, one set covers both sides, and no added load (D52) is weight 0."""
    return pd.DataFrame(
        {
            "entry_id": log["entry_id"],
            "date": log["date"],
            "exercise": log["lift"],
            "set_type": WORKING_SET_TYPES[0],
            "weight_kg": log["kg"].fillna(0.0).astype("float64"),
            "reps": log["reps"].astype("float64"),
        }
    )


def log_volume(
    log: pd.DataFrame,
    exercises: pd.DataFrame | None = None,
    daily_weight: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """One row per session of the app's strength log with D33's volume and D50's split. Its times
    come from the taps: `first_utc` is the session's start (else its first set), `last_utc` its
    last set; both are null when no set has a time (a card logged after the session). A session
    with no sets has no rows in the log, so none here."""
    if log.empty:
        return pd.DataFrame(columns=list(LOG_VOLUME_COLUMNS)).astype(LOG_VOLUME_COLUMNS)
    times = log.groupby("entry_id", sort=False).agg(
        date=("date", "first"),
        started=("started_at_utc", "first"),
        first_set=("at_utc", "min"),
        last_set=("at_utc", "max"),
    )
    first = times[["started", "first_set"]].min(axis=1)
    last = times["last_set"].fillna(first)
    seconds = (last - first).dt.total_seconds()
    base = times.assign(
        first_utc=first, last_utc=last, log_duration_s=seconds.where(seconds > 0)
    ).reset_index()[["entry_id", "date", "first_utc", "last_utc", "log_duration_s"]]
    s = log_sets(log).assign(count=1.0)
    out = _volume(base, s, ["entry_id"], exercises, daily_weight)
    out = out[list(LOG_VOLUME_COLUMNS)].astype(LOG_VOLUME_COLUMNS)
    order = ["date", "first_utc", "entry_id"]
    return out.sort_values(order, na_position="last", ignore_index=True)


def match_status(mf_count: int, garmin_count: int) -> str:
    """D32 status of a date with this many MacroFactor workouts and Garmin strength sessions."""
    if mf_count == 1 and garmin_count == 1:
        return "matched"
    if garmin_count == 0:
        return "mf_only"
    if mf_count == 0:
        return "garmin_only"
    return "ambiguous"


def match_log(strength: pd.DataFrame, logged: pd.DataFrame) -> tuple[dict, dict, dict]:
    """The log's sessions and the Garmin strength activities of their dates, matched by time
    (D109 amends D32 for log sessions), so two sessions on one date are not "several workouts".

    An activity starting from 15 minutes before a session's first tap to 15 minutes after its
    last is its candidate. One candidate that no other session claims: matched. None: log_only
    (never flagged). Several, or one shared: ambiguous. Sessions without times (a card logged
    afterwards) follow D32 by date among the activities no timed session claimed. Activities
    left over are garmin_only.

    Returns entry_id -> status, activity_id -> status, and activity_id -> entry_id if matched."""
    entries: dict[str, str] = {}
    activities: dict[int, str] = {}
    pairs: dict[int, str] = {}
    for day, day_log in logged.groupby("date", sort=True):
        acts = strength[strength["date"] == day]
        found: dict[str, list[int]] = {}
        for row in day_log[day_log["first_utc"].notna()].itertuples():
            near = acts[
                (acts["start_utc"] >= row.first_utc - LOG_MATCH_WINDOW)
                & (acts["start_utc"] <= row.last_utc + LOG_MATCH_WINDOW)
            ]
            found[row.entry_id] = [int(a) for a in near["activity_id"]]
        claims = Counter(a for ids in found.values() for a in ids)
        for entry_id, ids in found.items():
            if len(ids) == 1 and claims[ids[0]] == 1:
                entries[entry_id] = activities[ids[0]] = "matched"
                pairs[ids[0]] = entry_id
            elif not ids:
                entries[entry_id] = "log_only"
            else:
                entries[entry_id] = "ambiguous"
                activities.update(dict.fromkeys(ids, "ambiguous"))
        untimed = list(day_log.loc[day_log["first_utc"].isna(), "entry_id"])
        if untimed:
            free = [int(a) for a in acts["activity_id"] if int(a) not in claims]
            state = match_status(len(untimed), len(free))
            state = "log_only" if state == "mf_only" else state
            entries.update(dict.fromkeys(untimed, state))
            activities.update(dict.fromkeys(free, state))
            if state == "matched":
                pairs[free[0]] = untimed[0]
        for a in acts["activity_id"]:
            activities.setdefault(int(a), "garmin_only")
    return entries, activities, pairs


def match_micro(strength: pd.DataFrame, micro: pd.DataFrame) -> dict[int, str]:
    """Micro-sessions (D109) and Garmin strength activities: activity_id -> entry_id where an
    activity starts in a micro-session's window (15 minutes before its first tap to 15 after
    its last) and is the only one there, claimed by no other micro-session."""
    found: dict[str, list[int]] = {}
    for row in micro.itertuples():
        acts = strength[strength["date"] == row.date]
        near = acts[
            (acts["start_utc"] >= row.first_utc - LOG_MATCH_WINDOW)
            & (acts["start_utc"] <= row.last_utc + LOG_MATCH_WINDOW)
        ]
        found[row.entry_id] = [int(a) for a in near["activity_id"]]
    claims = Counter(a for ids in found.values() for a in ids)
    return {
        ids[0]: entry_id for entry_id, ids in found.items() if len(ids) == 1 and claims[ids[0]] == 1
    }
