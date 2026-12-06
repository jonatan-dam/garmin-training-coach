"""Build processed tables from the raw store, using only raw data and code (reproducible).

Snapshots are applied oldest first, so for each date (or activity) the most recently
fetched value wins; earlier snapshots stay in the raw store for as-of reconstruction.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import pandas as pd

from coach.ingest import fit_files
from coach.ingest.fit_files.importer import KIND as LOCAL_FIT_KIND
from coach.ingest.garmin_api import SOURCE
from coach.ingest.garmin_api.endpoints import ACTIVITY_DETAILS, ACTIVITY_FILE, ACTIVITY_WORKOUTS
from coach.storage.catalog import Catalog, FetchRecord
from coach.storage.raw_store import RawStore
from coach.transform import fit, garmin
from coach.transform.fit_cache import FitCache, decode_object

Parser = Callable[[Any], list[dict]]


def _latest_records(
    store: RawStore, catalog: Catalog, endpoint: str, parser: Parser, key: str
) -> dict[Any, dict]:
    latest: dict[Any, dict] = {}
    for fetch in catalog.fetches(SOURCE, endpoint):
        if not fetch.raw_path:
            continue
        payload = json.loads(store.read(fetch.raw_path))
        for record in parser(payload):
            latest[record[key]] = record
    return latest


def _frame(records: list[dict], key: str, key_dtype: str, columns: dict[str, str]) -> pd.DataFrame:
    df = pd.DataFrame(records, columns=[key, *columns])
    df = df.astype({key: key_dtype}, errors="raise")
    for column, dtype in columns.items():
        df[column] = df[column].astype(dtype)
    return df.sort_values(key).reset_index(drop=True)


WELLNESS_SOURCES = (
    ("daily_summaries", garmin.parse_daily_summaries, garmin.DAILY_SUMMARY_COLUMNS),
    ("sleep", garmin.parse_sleep, garmin.SLEEP_COLUMNS),
    ("hrv", garmin.parse_hrv, garmin.HRV_COLUMNS),
)


def _requested_dates(catalog: Catalog) -> pd.DatetimeIndex:
    """Every date covered by a successful wellness request, whether or not data came back."""
    dates: set[pd.Timestamp] = set()
    for endpoint, _parser, _columns in WELLNESS_SOURCES:
        for fetch in catalog.fetches(SOURCE, endpoint):
            if 200 <= fetch.http_status < 300 and "from" in fetch.params:
                dates.update(pd.date_range(fetch.params["from"], fetch.params["to"], freq="D"))
    return pd.DatetimeIndex(sorted(dates)).astype("datetime64[us]")


def build_daily_wellness(store: RawStore, catalog: Catalog) -> pd.DataFrame:
    """One row per requested calendar date; requested dates without data are null rows.

    Dates never requested have no row, so "not fetched" is distinguishable from "no data".
    """
    parts = []
    for endpoint, parser, columns in WELLNESS_SOURCES:
        records = _latest_records(store, catalog, endpoint, parser, "calendar_date")
        frame = _frame(list(records.values()), "calendar_date", "string", columns)
        frame["calendar_date"] = pd.to_datetime(frame["calendar_date"]).astype("datetime64[us]")
        parts.append(frame.set_index("calendar_date"))
    combined = pd.concat(parts, axis=1)
    requested = _requested_dates(catalog)
    combined = combined.reindex(requested.union(combined.index))
    combined.index.name = "calendar_date"
    return combined.reset_index()


def build_activities(store: RawStore, catalog: Catalog) -> pd.DataFrame:
    """Activity list rows, with detail fields where details were fetched (else null)."""
    records = _latest_records(store, catalog, "activities", garmin.parse_activities, "activity_id")
    details = _latest_records(
        store, catalog, ACTIVITY_DETAILS.name, garmin.parse_activity_details, "activity_id"
    )
    no_details = dict.fromkeys(garmin.ACTIVITY_DETAIL_COLUMNS) | {"has_details": False}
    merged = [r | details.get(r["activity_id"], no_details) for r in records.values()]
    columns = {k: v for k, v in garmin.ACTIVITY_COLUMNS.items() if k != "activity_id"}
    columns |= garmin.ACTIVITY_DETAIL_COLUMNS
    df = _frame(merged, "activity_id", "Int64", columns)
    return df.sort_values(["start_utc", "activity_id"]).reset_index(drop=True)


def build_activity_workouts(store: RawStore, catalog: Catalog) -> pd.DataFrame:
    """The workouts done during each activity (M9 scope item 5), newest response per activity.
    Responses without a body (no workout, or a refused request) add no rows."""
    latest: dict[int, list[dict]] = {}
    for fetch in catalog.fetches(SOURCE, ACTIVITY_WORKOUTS.name):  # oldest first
        activity_id = fetch.params.get("activity_id")
        if activity_id is None or not 200 <= fetch.http_status < 300:
            continue
        body = store.read(fetch.raw_path) if fetch.raw_path else b""
        payload = json.loads(body) if body.strip() else []
        latest[int(activity_id)] = garmin.parse_activity_workouts(payload, int(activity_id))
    rows = [row for records in latest.values() for row in records]
    columns = garmin.ACTIVITY_WORKOUT_COLUMNS
    df = pd.DataFrame(rows, columns=list(columns)).astype(columns)
    return df.sort_values(["activity_id", "workout_index"], kind="stable").reset_index(drop=True)


# A local FIT file belongs to the activity whose start is within this of the FIT start.
FIT_MATCH_TOLERANCE = pd.Timedelta(seconds=60)


@dataclass
class FitTables:
    files: pd.DataFrame
    records: pd.DataFrame
    laps: pd.DataFrame
    sets: pd.DataFrame


def _stored_fit_objects(catalog: Catalog) -> Iterator[tuple[str, int | None, FetchRecord]]:
    """(origin, activity id if known, fetch): API downloads first, then local imports."""
    seen: set[str] = set()
    sources = (
        ("api", SOURCE, ACTIVITY_FILE.name),
        ("local", fit_files.SOURCE, LOCAL_FIT_KIND),
    )
    for origin, source, endpoint in sources:
        for fetch in catalog.fetches(source, endpoint):
            if not fetch.raw_path or fetch.raw_path in seen:
                continue
            seen.add(fetch.raw_path)
            yield origin, fetch.params.get("activity_id"), fetch


def _match_activity(start, activities: pd.DataFrame) -> int | None:
    if start is None or activities.empty:
        return None
    gaps = (activities["start_utc"] - pd.Timestamp(start)).abs()
    if gaps.isna().all() or gaps.min() > FIT_MATCH_TOLERANCE:
        return None
    return int(activities.loc[gaps.idxmin(), "activity_id"])


def _table(frames: list[pd.DataFrame], columns: dict[str, str], sort: list[str]) -> pd.DataFrame:
    frames = [frame for frame in frames if len(frame)]
    if frames:
        df = pd.concat(frames, ignore_index=True)
    else:
        df = pd.DataFrame(columns=list(columns))
    df = df[list(columns)].astype(columns)
    return df.sort_values(sort, kind="stable").reset_index(drop=True)


def build_fit_tables(
    store: RawStore, catalog: Catalog, activities: pd.DataFrame, cache: FitCache | None = None
) -> FitTables:
    """FIT-derived tables. The same recording from the API and a local import is used once
    (API copy preferred); local files are linked to activities by start time. With a cache,
    only files not decoded before are read and decoded."""
    files, records, laps, sets = [], [], [], []
    identities: set[tuple] = set()
    for origin, activity_id, fetch in _stored_fit_objects(catalog):
        raw_path = fetch.raw_path
        load = lambda path=raw_path: store.read(path)  # noqa: E731
        decoded = cache.get(fetch.sha256, load) if cache else decode_object(load())
        for activity in decoded:
            if activity.identity in identities:
                continue
            identities.add(activity.identity)
            linked = activity_id
            if linked is None:
                linked = _match_activity(activity.start_utc, activities)
            files.append(activity.file_row | {"origin": origin, "activity_id": linked})
            records.append(activity.records.assign(activity_id=linked))
            laps.append(activity.laps.assign(activity_id=linked))
            sets.append(activity.sets.assign(activity_id=linked))
    return FitTables(
        files=_table([pd.DataFrame(files)], fit.FILE_COLUMNS, ["start_utc", "fit_sha256"]),
        records=_table(records, fit.RECORD_COLUMNS, ["fit_sha256", "time_utc"]),
        laps=_table(laps, fit.LAP_COLUMNS, ["fit_sha256", "lap_index"]),
        sets=_table(sets, fit.SET_COLUMNS, ["fit_sha256", "set_index"]),
    )
