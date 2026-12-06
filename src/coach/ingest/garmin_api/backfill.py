"""Historical backfill: walk a long range one calendar month at a time, newest month first.

Each month fetches wellness data and the activity listing, then details and files for the
month's activities. Everything is recorded in the catalog as it arrives, so a run can stop
at any request (budget used up, Garmin unavailable) and the next run resumes: settled months
and already fetched activities are skipped. Newest first means the most useful recent history
is complete first if the API starts refusing requests.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta

from coach.ingest.garmin_api.client import GarminUnavailable
from coach.ingest.garmin_api.endpoints import ACTIVITY_ENDPOINTS, ActivityEndpoint
from coach.ingest.garmin_api.fetch import BudgetExhausted, Fetcher


def month_batches(start: date, end: date) -> Iterator[tuple[date, date]]:
    """Calendar months overlapping [start, end], clipped to it, newest first."""
    if end < start:
        raise ValueError(f"end date {end} is before start date {start}")
    month_start = end.replace(day=1)
    while month_start >= start.replace(day=1):
        month_end = (month_start + timedelta(days=31)).replace(day=1) - timedelta(days=1)
        yield max(month_start, start), min(month_end, end)
        month_start = (month_start - timedelta(days=1)).replace(day=1)


@dataclass(frozen=True)
class BatchReport:
    start: date
    end: date
    requests: int
    activities: int
    forbidden: int

    def line(self) -> str:
        text = f"{self.start:%Y-%m}: {self.requests} requests, {self.activities} activities" + (
            f", {self.forbidden} refused (HTTP 403)" if self.forbidden else ""
        )
        return text if self.requests else text + " (already complete)"


@dataclass
class BackfillResult:
    batches: list[BatchReport] = field(default_factory=list)
    requests: int = 0
    stopped: str | None = None  # why the run stopped early; None if the range is complete


def backfill(
    fetcher: Fetcher,
    start: date,
    end: date,
    activity_endpoints: Iterable[ActivityEndpoint] = ACTIVITY_ENDPOINTS,
    progress: Callable[[str], None] = lambda _line: None,
) -> BackfillResult:
    result = BackfillResult()
    endpoints = tuple(activity_endpoints)
    first_request = fetcher.requests_made
    for lo, hi in month_batches(start, end):
        before = fetcher.requests_made
        try:
            fetcher.fetch_range(lo, hi, skip_settled=True)
            ids = fetcher.listed_activity_ids(lo, hi)
            forbidden = fetcher.fetch_activities(ids, endpoints).forbidden
        except (BudgetExhausted, GarminUnavailable) as exc:
            result.stopped = f"{lo:%Y-%m}: {exc}"
            break
        finally:
            result.requests = fetcher.requests_made - first_request
        report = BatchReport(lo, hi, fetcher.requests_made - before, len(ids), forbidden)
        result.batches.append(report)
        progress(report.line())
    return result
