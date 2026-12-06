"""Body weight from both sources (D13): every weigh-in, and one value per date.

MacroFactor is primary; Garmin fills dates without a MacroFactor weigh-in, using the day's
earliest Garmin weigh-in (least affected by that day's food and drink).
"""

from __future__ import annotations

import json

import pandas as pd

from coach.ingest.garmin_api import SOURCE
from coach.ingest.garmin_api.endpoints import WEIGHT
from coach.storage.catalog import Catalog
from coach.storage.raw_store import RawStore
from coach.transform import garmin

BODY_WEIGHT_COLUMNS = {
    "date": "datetime64[us]",
    "measured_utc": "datetime64[us, UTC]",  # null for MacroFactor (no time of day)
    "weight_kg": "float64",
    "body_fat_pct": "float64",
    "source": "string",  # macrofactor / garmin
    "export_ts": "datetime64[us]",  # MacroFactor export the value came from; null for Garmin
}
DAILY_BODY_WEIGHT_COLUMNS = {
    "date": "datetime64[us]",
    "weight_kg": "float64",
    "body_fat_pct": "float64",
    "source": "string",
}
SOURCE_ORDER = {"macrofactor": 0, "garmin": 1}


def build_garmin_weight(store: RawStore, catalog: Catalog) -> pd.DataFrame:
    """Garmin weigh-ins. For each date, the newest successful fetch covering it wins, so a
    weigh-in deleted in Garmin Connect disappears once its date is fetched again."""
    by_date: dict[str, list[dict]] = {}
    for fetch in catalog.fetches(SOURCE, WEIGHT.name):
        if not (200 <= fetch.http_status < 300) or "from" not in fetch.params:
            continue
        payload = json.loads(store.read(fetch.raw_path)) if fetch.raw_path else []
        records = garmin.parse_weight(payload)
        for day in pd.date_range(fetch.params["from"], fetch.params["to"], freq="D"):
            key = day.date().isoformat()
            by_date[key] = [r for r in records if r["calendar_date"] == key]
    rows = [record for records in by_date.values() for record in records]
    df = pd.DataFrame(rows, columns=list(garmin.WEIGHT_COLUMNS)).astype(garmin.WEIGHT_COLUMNS)
    return pd.DataFrame(
        {
            "date": pd.to_datetime(df["calendar_date"]).astype("datetime64[us]"),
            "measured_utc": df["measured_utc"],
            "weight_kg": df["weight_kg"],
            "body_fat_pct": df["body_fat_pct"],
            "source": "garmin",
        }
    )


def build_body_weight(scale_weight: pd.DataFrame, garmin_weight: pd.DataFrame) -> pd.DataFrame:
    """Every weigh-in from both sources, by date, source, then time."""
    frames = [
        scale_weight.assign(
            source="macrofactor",
            measured_utc=pd.Series(pd.NaT, index=scale_weight.index, dtype="datetime64[us, UTC]"),
        ),
        garmin_weight.assign(export_ts=pd.NaT),
    ]
    frames = [frame for frame in frames if len(frame)]
    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    df = df.reindex(columns=list(BODY_WEIGHT_COLUMNS)).astype(BODY_WEIGHT_COLUMNS)
    order = df["source"].map(SOURCE_ORDER)
    df = df.assign(_order=order).sort_values(["date", "_order", "measured_utc"], kind="stable")
    return df.drop(columns="_order").reset_index(drop=True)


def build_daily_body_weight(body_weight: pd.DataFrame) -> pd.DataFrame:
    """One weight per date: MacroFactor's if any, else Garmin's earliest of the day (D13).
    `body_weight` is already sorted so that this is the first row of each date."""
    daily = body_weight.drop_duplicates("date", keep="first")
    return (
        daily[list(DAILY_BODY_WEIGHT_COLUMNS)]
        .astype(DAILY_BODY_WEIGHT_COLUMNS)
        .reset_index(drop=True)
    )
