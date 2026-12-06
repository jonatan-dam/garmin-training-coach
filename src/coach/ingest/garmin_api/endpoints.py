"""Endpoints used by the client. Every path must exist in the pinned spec (see tests)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

# Server from the spec's `servers` list; token URL from the Personal API page.
BASE_URL = "https://personal.connectapi.garmin.com"
TOKEN_URL = f"{BASE_URL}/personalapitoken-service/personal-api/personal-api-key/token"

# Page size for the activity search; the spec documents a default of 99 and no maximum.
ACTIVITY_PAGE_SIZE = 99


@dataclass(frozen=True)
class Endpoint:
    name: str
    path: str  # exactly as in the spec, with {placeholders}
    max_days: int | None  # documented maximum date range per request (inclusive days)
    date_style: Literal["query", "path"]
    start_param: str
    end_param: str
    paged: bool = False
    suffix: str = ".json"

    def request(self, start: date, end: date) -> tuple[str, dict[str, str]]:
        """Concrete path and query parameters for one date range."""
        dates = {self.start_param: start.isoformat(), self.end_param: end.isoformat()}
        if self.date_style == "path":
            return self.path.format(**dates), {}
        return self.path, dates


DAILY_SUMMARIES = Endpoint(
    "daily_summaries",
    "/usersummary-service/v2/dailysummaries",
    365,
    "query",
    "startDate",
    "endDate",
)
SLEEP = Endpoint(
    "sleep", "/sleep-service/sleep/dailySleepSummariesByDate", 31, "query", "startDate", "endDate"
)
# The spec does not state a maximum range for HRV; use small chunks to be safe.
HRV = Endpoint(
    "hrv", "/hrv-service/hrv/daily/{fromDate}/{toDate}", 28, "path", "fromDate", "toDate"
)
ACTIVITIES = Endpoint(
    "activities",
    "/activitylist-service/activities/search/activities",
    None,
    "query",
    "startDate",
    "endDate",
    paged=True,
)

# Every weigh-in in the range. The spec does not state a maximum range; chunk as for HRV.
WEIGHT = Endpoint(
    "weight", "/weight-service/weight/all/{startDate}/{endDate}", 28, "path", "startDate", "endDate"
)

WELLNESS_ENDPOINTS = (DAILY_SUMMARIES, SLEEP, HRV)
ALL_ENDPOINTS = (*WELLNESS_ENDPOINTS, WEIGHT, ACTIVITIES)


@dataclass(frozen=True)
class ActivityEndpoint:
    """A per-activity endpoint, addressed by `{activityId}` in the path."""

    name: str
    path: str  # exactly as in the spec
    suffix: str  # file suffix of the stored response body

    def request(self, activity_id: int) -> str:
        return self.path.format(activityId=activity_id)


ACTIVITY_DETAILS = ActivityEndpoint(
    "activity_details", "/activity-service/activity/{activityId}", ".json"
)
ACTIVITY_WORKOUTS = ActivityEndpoint(
    "activity_workouts", "/activity-service/activity/{activityId}/workouts", ".json"
)
# The spec gives the content type `application/x-zip-compressed`: the original file, zipped.
ACTIVITY_FILE = ActivityEndpoint(
    "activity_file", "/download-service/files/activity/{activityId}", ".zip"
)

ACTIVITY_ENDPOINTS = (ACTIVITY_DETAILS, ACTIVITY_WORKOUTS, ACTIVITY_FILE)


def date_chunks(start: date, end: date, max_days: int | None) -> Iterator[tuple[date, date]]:
    """Split an inclusive date range into consecutive ranges of at most `max_days` days."""
    if end < start:
        raise ValueError(f"end date {end} is before start date {start}")
    if max_days is None:
        yield start, end
        return
    cursor = start
    while cursor <= end:
        chunk_end = min(cursor + timedelta(days=max_days - 1), end)
        yield cursor, chunk_end
        cursor = chunk_end + timedelta(days=1)
