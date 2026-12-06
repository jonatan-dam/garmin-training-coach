"""M4: month-by-month backfill, resume, request budget, clean stops, and yearly coverage."""

from datetime import date, datetime, timedelta

import pytest

from coach.ingest.garmin_api.auth import AuthError
from coach.ingest.garmin_api.backfill import backfill, month_batches
from coach.ingest.garmin_api.endpoints import ACTIVITY_DETAILS, ACTIVITY_FILE, ACTIVITY_PAGE_SIZE
from coach.pipeline import rebuild, summarize
from coach.storage.catalog import Catalog
from tests.conftest import FakeGarmin, activity, activity_details, fit_file, zipped

START, END = date(2026, 7, 15), date(2026, 9, 30)
LATER = "2026-10-30T12:00:00.000000+00:00"  # every date in the range is settled by then
RUNS = {
    1: datetime(2026, 7, 20, 6),
    2: datetime(2026, 8, 3, 6),
    3: datetime(2026, 8, 17, 6),
    4: datetime(2026, 9, 9, 6),
}


def _fake() -> FakeGarmin:
    fake = FakeGarmin()
    fake.fill(START, END)
    fake.activities = [activity(i, start) for i, start in RUNS.items()]
    fake.details = {i: activity_details(i) for i in RUNS}
    fake.files = {i: zipped({f"{i}.fit": fit_file(s, serial=7)}) for i, s in RUNS.items()}
    return fake


def _urls(fake: FakeGarmin) -> list[str]:
    return [str(r.url) for r in fake.requests]


def _paths(fake: FakeGarmin, fragment: str) -> list[str]:
    return [u for u in _urls(fake) if fragment in u]


def test_month_batches_are_clipped_and_newest_first():
    assert list(month_batches(date(2025, 12, 20), date(2026, 2, 10))) == [
        (date(2026, 2, 1), date(2026, 2, 10)),
        (date(2026, 1, 1), date(2026, 1, 31)),
        (date(2025, 12, 20), date(2025, 12, 31)),
    ]
    assert list(month_batches(date(2024, 2, 5), date(2024, 2, 5))) == [
        (date(2024, 2, 5), date(2024, 2, 5))
    ]
    with pytest.raises(ValueError):
        list(month_batches(date(2026, 2, 1), date(2026, 1, 1)))


def test_backfill_fetches_everything_within_documented_ranges(make_fetcher):
    fake = _fake()
    result = backfill(make_fetcher(fake, now=lambda: LATER), START, END)
    assert result.stopped is None
    assert [b.start for b in result.batches] == [date(2026, 9, 1), date(2026, 8, 1), START]
    assert [b.activities for b in result.batches] == [1, 2, 1]
    for request in fake.requests:
        q = request.url.params
        lo, hi = q.get("startDate"), q.get("endDate")
        if "/hrv-service/" in request.url.path:
            lo, hi = request.url.path.split("/")[-2:]
        if lo:  # every range request stays inside one month, so within every documented limit
            assert lo[:7] == hi[:7]
    assert len(_paths(fake, "/activity-service/activity/")) == 8  # details + workouts
    assert len(_paths(fake, "/download-service/")) == 4
    assert result.requests == len(fake.requests)


def test_rerun_after_complete_backfill_requests_nothing(make_fetcher):
    backfill(make_fetcher(_fake(), now=lambda: LATER), START, END)
    fake = _fake()
    result = backfill(make_fetcher(fake, now=lambda: LATER), START, END)
    assert fake.requests == []
    assert result.stopped is None and all(b.requests == 0 for b in result.batches)
    assert "(already complete)" in result.batches[0].line()


@pytest.mark.parametrize("budget", [1, 5, 13, 20])
def test_interrupted_backfill_resumes_without_repeating_requests(make_fetcher, budget):
    first = _fake()
    fetcher = make_fetcher(first, now=lambda: LATER)
    fetcher.budget = budget
    stopped = backfill(fetcher, START, END)
    assert len(first.requests) == budget  # the budget is respected exactly
    assert stopped.stopped and "budget" in stopped.stopped

    second = _fake()
    resumed = backfill(make_fetcher(second, now=lambda: LATER), START, END)
    assert resumed.stopped is None
    assert not set(_urls(first)) & set(_urls(second))

    # Together the two runs made exactly the requests of one uninterrupted backfill.
    complete = _fake()
    fresh = make_fetcher(complete, now=lambda: LATER)
    fresh.catalog = Catalog(fresh.catalog.path.with_name("uninterrupted.sqlite"))
    backfill(fresh, START, END)
    fresh.catalog.close()
    assert sorted(_urls(first) + _urls(second)) == sorted(_urls(complete))


def test_recent_unsettled_days_are_fetched_again(make_fetcher):
    same_day = (END + timedelta(days=1)).isoformat() + "T08:00:00.000000+00:00"
    backfill(make_fetcher(_fake(), now=lambda: same_day), START, END)
    fake = _fake()
    backfill(make_fetcher(fake, now=lambda: LATER), START, END)
    sleep = _paths(fake, "/sleep-service/")
    assert sleep and all("startDate=2026-09-01" in u for u in sleep)  # only the newest month
    assert len(_paths(fake, "/activitylist-service/")) == 1
    assert not _paths(fake, "/activity-service/")  # activities are fetched once regardless


def test_listing_interrupted_between_pages_is_fetched_again(make_fetcher):
    fake = FakeGarmin()
    day = datetime(2026, 9, 2, 6)
    fake.activities = [activity(i, day + timedelta(minutes=i)) for i in range(1, 101)]
    fetcher = make_fetcher(fake, now=lambda: LATER)
    # September: wellness (1 summary, 1 sleep, 2 HRV), 2 weight, then one listing page.
    fetcher.budget = 4 + 2 + 1
    backfill(fetcher, date(2026, 9, 1), date(2026, 9, 30), activity_endpoints=())
    assert len(_paths(fake, "/activitylist-service/")) == 1

    again = FakeGarmin(activities=fake.activities)
    resumed = backfill(
        make_fetcher(again, now=lambda: LATER),
        date(2026, 9, 1),
        date(2026, 9, 30),
        activity_endpoints=(),
    )
    pages = _paths(again, "/activitylist-service/")
    assert [p for p in pages if "start=0&" in p] and len(pages) == 2
    assert resumed.batches[0].activities == 100 > ACTIVITY_PAGE_SIZE


def test_rate_limit_storm_stops_cleanly_and_resumes(make_fetcher):
    fake = _fake()
    fake.forced_statuses = [429] * 5  # every retry of the first request is refused
    result = backfill(make_fetcher(fake, now=lambda: LATER), START, END)
    assert result.batches == []
    assert result.stopped and "429" in result.stopped and result.stopped.startswith("2026-09")

    resumed = backfill(make_fetcher(_fake(), now=lambda: LATER), START, END)
    assert resumed.stopped is None and len(resumed.batches) == 3


def test_one_refused_activity_is_recorded_and_retried(settings, make_fetcher):
    fake = _fake()
    fake.forbidden = {2}
    result = backfill(make_fetcher(fake, now=lambda: LATER), START, END)
    assert result.stopped is None
    assert result.batches[1].forbidden == 3  # details, workouts and file of activity 2
    assert "3 refused (HTTP 403)" in result.batches[1].line()
    assert len(_paths(fake, "/download-service/")) == 4

    again = _fake()
    backfill(make_fetcher(again, now=lambda: LATER), START, END)
    assert {u.split("/")[-1] for u in _paths(again, "/download-service/")} == {"2"}


def test_several_refused_activities_in_a_row_mean_the_key_is_refused(make_fetcher):
    fake = _fake()
    fake.forbidden = {2, 3}
    with pytest.raises(AuthError, match="403"):
        backfill(make_fetcher(fake, now=lambda: LATER), START, END)


def test_workouts_can_be_skipped(make_fetcher):
    fake = _fake()
    backfill(make_fetcher(fake), START, END, activity_endpoints=(ACTIVITY_DETAILS, ACTIVITY_FILE))
    assert not _paths(fake, "/workouts")
    assert len(_paths(fake, "/download-service/")) == 4


def test_coverage_per_year_with_devices(settings, make_fetcher):
    fake = FakeGarmin()
    fake.fill(date(2025, 12, 30), date(2026, 1, 2), skip={date(2025, 12, 31)})
    old, new = datetime(2025, 12, 30, 6), datetime(2026, 1, 2, 6)
    fake.activities = [activity(1, old), activity(2, new), activity(3, new + timedelta(hours=5))]
    fake.details = {1: activity_details(1, rpe=40), 2: activity_details(2)}
    fake.files = {
        1: zipped({"1.fit": fit_file(old, serial=1, product=2)}),
        2: zipped({"2.fit": fit_file(new, serial=2, product=3)}),
    }
    backfill(make_fetcher(fake), date(2025, 12, 30), date(2026, 1, 2))
    with Catalog(settings.catalog_path) as catalog:
        coverage = rebuild(settings, catalog).coverage
    rows = coverage.set_index("year")
    assert rows.loc[2025, ["days_requested", "days_daily_summary", "days_sleep"]].tolist() == [
        2,
        1,
        1,
    ]
    assert rows.loc[
        2026, ["activities", "with_details", "with_fit", "with_watch_rpe"]
    ].tolist() == [
        2,
        1,
        1,
        0,
    ]
    assert rows.loc[2025, "with_watch_rpe"] == 1
    assert rows.loc[2025, "devices"] != rows.loc[2026, "devices"]
    assert rows.loc[2026, "devices"].endswith("(1)")
    out = summarize(settings)
    assert "coverage per year" in out and "  2025  days   2 /   1 /   1 /   1" in out
