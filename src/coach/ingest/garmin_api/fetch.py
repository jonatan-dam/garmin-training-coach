"""Fetch date ranges from the Personal API into the raw store and catalog."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import httpx

from coach.ingest.garmin_api import SOURCE
from coach.ingest.garmin_api.auth import AuthError
from coach.ingest.garmin_api.client import GarminClient
from coach.ingest.garmin_api.endpoints import (
    ACTIVITIES,
    ACTIVITY_ENDPOINTS,
    ACTIVITY_PAGE_SIZE,
    ALL_ENDPOINTS,
    ActivityEndpoint,
    Endpoint,
    date_chunks,
)
from coach.storage.catalog import Catalog, FetchRecord
from coach.storage.raw_store import RawStore
from coach.transform import garmin

# The spec documents 404 for "no activity exists for the specified activity ID". It is
# recorded like a success, so an activity deleted in Garmin Connect is not asked for again.
FINAL_STATUSES = (404,)
# The spec also documents 403 for the per-activity endpoints. One refused activity is recorded
# and skipped (and asked for again next run); several in a row mean the key itself is refused.
MAX_CONSECUTIVE_FORBIDDEN = 3

# Values can change after the fact (risk 8), so a date counts as settled only once it was
# fetched at least this many days later. Only settled data is skipped when skipping is asked.
SETTLED_DAYS = 7


class BudgetExhausted(Exception):
    """The request budget for this run is used up."""


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


@dataclass
class FetchStats:
    requests: int = 0
    new_objects: int = 0
    forbidden: int = 0


def _ok(fetch: FetchRecord) -> bool:
    return 200 <= fetch.http_status < 300


def _settled(fetch: FetchRecord, day: date) -> bool:
    fetched = datetime.fromisoformat(fetch.fetched_at).date()
    return fetched >= day + timedelta(days=SETTLED_DAYS)


def _is_range(fetch: FetchRecord, start: date, end: date) -> bool:
    return (
        fetch.params.get("from") == start.isoformat() and fetch.params.get("to") == end.isoformat()
    )


@dataclass
class Fetcher:
    client: GarminClient
    store: RawStore
    catalog: Catalog
    now: Callable[[], str] = utc_now_iso
    budget: int | None = None  # maximum requests for this fetcher (None: unlimited)
    requests_made: int = 0
    new_objects_saved: int = 0  # over this fetcher's life, so it survives a failed run

    def _get(
        self, path: str, params: dict | None = None, accept: tuple[int, ...] = ()
    ) -> httpx.Response:
        """One request, counted against the budget (the client's retries are not counted)."""
        if self.budget is not None and self.requests_made >= self.budget:
            raise BudgetExhausted(f"request budget of {self.budget} used up")
        self.requests_made += 1
        return self.client.get(path, params, accept=accept)

    def save(
        self, endpoint: Endpoint | ActivityEndpoint, params: dict, response: httpx.Response
    ) -> bool:
        """Store the response body unchanged and record it. Returns True if the bytes were new."""
        body = response.content if response.is_success else b""
        stored = self.store.put(body, SOURCE, endpoint.name, endpoint.suffix) if body else None
        self.catalog.record(
            source=SOURCE,
            endpoint=endpoint.name,
            params=params,
            fetched_at=self.now(),
            http_status=response.status_code,
            sha256=stored.sha256 if stored else None,
            raw_path=stored.relpath if stored else None,
            is_new=bool(stored and stored.is_new),
        )
        is_new = bool(stored and stored.is_new)
        self.new_objects_saved += is_new
        return is_new

    def fetch_range(
        self,
        start: date,
        end: date,
        endpoints: Iterable[Endpoint] = ALL_ENDPOINTS,
        skip_settled: bool = False,
    ) -> FetchStats:
        """Fetch every chunk of the range. With `skip_settled`, chunks whose data is already
        settled in the catalog are not requested again (backfill uses this, `coach fetch` not)."""
        stats = FetchStats()
        for endpoint in endpoints:
            if endpoint.paged:
                if not (skip_settled and self._settled_listing(endpoint, start, end)):
                    self._fetch_paged(endpoint, start, end, stats)
                continue
            settled = self._settled_dates(endpoint) if skip_settled else set()
            for chunk_start, chunk_end in date_chunks(start, end, endpoint.max_days):
                days = (chunk_end - chunk_start).days + 1
                if all(chunk_start + timedelta(days=i) in settled for i in range(days)):
                    continue
                path, query = endpoint.request(chunk_start, chunk_end)
                response = self._get(path, query or None)
                params = {"from": chunk_start.isoformat(), "to": chunk_end.isoformat()}
                stats.requests += 1
                stats.new_objects += self.save(endpoint, params, response)
        return stats

    def _fetch_paged(self, endpoint: Endpoint, start: date, end: date, stats: FetchStats) -> None:
        offset = 0
        while True:
            path, query = endpoint.request(start, end)
            query |= {"start": offset, "limit": ACTIVITY_PAGE_SIZE, "sortOrder": "asc"}
            response = self._get(path, query)
            params = {"from": start.isoformat(), "to": end.isoformat(), "start": offset}
            stats.requests += 1
            stats.new_objects += self.save(endpoint, params, response)
            items = response.json() if response.content else []
            if len(items) < ACTIVITY_PAGE_SIZE:
                return
            offset += ACTIVITY_PAGE_SIZE

    def _settled_dates(self, endpoint: Endpoint) -> set[date]:
        """Dates covered by a successful request made at least SETTLED_DAYS after the date."""
        dates: set[date] = set()
        for fetch in self.catalog.fetches(SOURCE, endpoint.name):
            if not _ok(fetch) or "from" not in fetch.params:
                continue
            day = date.fromisoformat(fetch.params["from"])
            last = date.fromisoformat(fetch.params["to"])
            while day <= last and _settled(fetch, day):
                dates.add(day)
                day += timedelta(days=1)
        return dates

    def _settled_listing(self, endpoint: Endpoint, start: date, end: date) -> bool:
        """True if pages 0, 1, ... of exactly this range are stored, fetched settled, up to
        a last page with fewer than a full page of items (an interrupted listing is not)."""
        pages = {
            fetch.params["start"]: fetch
            for fetch in self.catalog.fetches(SOURCE, endpoint.name)
            if _ok(fetch) and fetch.raw_path and _is_range(fetch, start, end)
            if _settled(fetch, end)
        }
        offset = 0
        while offset in pages:
            if len(json.loads(self.store.read(pages[offset].raw_path))) < ACTIVITY_PAGE_SIZE:
                return True
            offset += ACTIVITY_PAGE_SIZE
        return False

    def listed_activity_ids(self, start: date, end: date) -> list[int]:
        """Activity ids in the newest stored pages of a listing of exactly this range."""
        pages = {
            fetch.params["start"]: fetch
            for fetch in self.catalog.fetches(SOURCE, ACTIVITIES.name)
            if _ok(fetch) and fetch.raw_path and _is_range(fetch, start, end)
        }
        ids = {
            record["activity_id"]
            for fetch in pages.values()
            for record in garmin.parse_activities(json.loads(self.store.read(fetch.raw_path)))
        }
        return sorted(ids)

    def _done(self, endpoint: ActivityEndpoint) -> set[int]:
        """Activity ids already fetched from this endpoint (success or a final 404)."""
        return {
            fetch.params["activity_id"]
            for fetch in self.catalog.fetches(SOURCE, endpoint.name)
            if fetch.http_status < 300 or fetch.http_status in FINAL_STATUSES
        }

    def fetch_activities(
        self,
        activity_ids: Iterable[int],
        endpoints: Iterable[ActivityEndpoint] = ACTIVITY_ENDPOINTS,
    ) -> FetchStats:
        """Details, workouts and original file for each activity, each fetched only once."""
        stats = FetchStats()
        ids = sorted(set(activity_ids))
        forbidden_in_a_row = 0
        for endpoint in endpoints:
            done = self._done(endpoint)
            for activity_id in ids:
                if activity_id in done:
                    continue
                response = self._get(endpoint.request(activity_id), accept=(*FINAL_STATUSES, 403))
                stats.requests += 1
                stats.new_objects += self.save(endpoint, {"activity_id": activity_id}, response)
                if response.status_code != 403:
                    forbidden_in_a_row = 0
                    continue
                stats.forbidden += 1
                forbidden_in_a_row += 1
                if forbidden_in_a_row >= MAX_CONSECUTIVE_FORBIDDEN:
                    raise AuthError(
                        f"Garmin refused {forbidden_in_a_row} activities in a row (HTTP 403). "
                        "The access token or API key may be invalid or expired: run "
                        "`coach auth check`."
                    )
        return stats
