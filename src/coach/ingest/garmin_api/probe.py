"""History-depth probe: sample single days going back in time to see where each data type starts.

Probe responses are real data, so they are stored and catalogued like any other fetch.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, timedelta

from coach.ingest.garmin_api.endpoints import ACTIVITIES, DAILY_SUMMARIES, HRV, SLEEP
from coach.ingest.garmin_api.fetch import Fetcher
from coach.transform import garmin

PARSERS = {
    DAILY_SUMMARIES.name: garmin.parse_daily_summaries,
    SLEEP.name: garmin.parse_sleep,
    HRV.name: garmin.parse_hrv,
}


@dataclass
class ProbeResult:
    days_with_data: dict[str, list[date]] = field(default_factory=dict)
    days_without_data: dict[str, list[date]] = field(default_factory=dict)
    earliest_activity_local: str | None = None


def probe_dates(today: date, years: int = 12) -> list[date]:
    """Today, then roughly every 6 months back for `years` years."""
    return [today - timedelta(days=round(182.5 * k)) for k in range(years * 2 + 1)]


def probe_history(fetcher: Fetcher, today: date, years: int = 12) -> ProbeResult:
    result = ProbeResult()
    for endpoint in (DAILY_SUMMARIES, SLEEP, HRV):
        with_data, without = [], []
        for day in probe_dates(today, years):
            path, query = endpoint.request(day, day)
            response = fetcher.client.get(path, query or None)
            fetcher.save(endpoint, {"from": day.isoformat(), "to": day.isoformat()}, response)
            records = PARSERS[endpoint.name](response.json()) if response.content else []
            has_measurements = any(
                any(v is not None for k, v in r.items() if k != "calendar_date") for r in records
            )
            (with_data if has_measurements else without).append(day)
        result.days_with_data[endpoint.name] = with_data
        result.days_without_data[endpoint.name] = without

    # Earliest activity: search with ascending sort and a page of one (all optional params).
    response = fetcher.client.get(ACTIVITIES.path, {"start": 0, "limit": 1, "sortOrder": "asc"})
    fetcher.save(ACTIVITIES, {"probe": "earliest"}, response)
    items = json.loads(response.content) if response.content else []
    if items:
        result.earliest_activity_local = items[0].get("startTimeLocal")
    return result
