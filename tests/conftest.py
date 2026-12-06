"""Shared fixtures. All data here is synthetic; tests never touch the network or real data."""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import keyring
import pytest
from garmin_fit_sdk import Encoder, Profile
from keyring.backend import KeyringBackend

from coach.config import Settings
from coach.ingest.garmin_api.auth import AccessToken
from coach.ingest.garmin_api.client import GarminClient
from coach.ingest.garmin_api.endpoints import BASE_URL, TOKEN_URL
from coach.ingest.garmin_api.fetch import Fetcher
from coach.storage.catalog import Catalog
from coach.storage.raw_store import RawStore

FAKE_API_KEY = "synthetic-api-key-0123456789"
FAKE_TOKEN = "synthetic-access-token-abcdef"


class MemoryKeyring(KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def __init__(self):
        super().__init__()
        self.passwords: dict[tuple[str, str], str] = {}

    def get_password(self, service, username):
        return self.passwords.get((service, username))

    def set_password(self, service, username, password):
        self.passwords[(service, username)] = password

    def delete_password(self, service, username):
        self.passwords.pop((service, username), None)


@pytest.fixture
def memory_keyring():
    previous = keyring.get_keyring()
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    yield backend
    keyring.set_keyring(previous)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "TrainingData", db_dir=tmp_path / "local")


# --- Synthetic payloads shaped from the pinned spec's schemas ---------------------------


def summary(day: date, rhr: int | None = 50, includes_wellness: bool = True, **extra) -> dict:
    item = {
        "calendarDate": day.isoformat(),
        "includesWellnessData": includes_wellness,
        "heartRate": {"restingValue": rhr, "minValue": 45, "maxValue": 150},
        "stress": {"avgLevel": 30, "maxLevel": 90},
        "bodyBattery": {"minValue": 20, "maxValue": 90, "chargedValue": 60, "drainedValue": 55},
        "intensityMinutes": {"moderate": 20, "vigorous": 10},
        "movement": {"steps": {"value": 8000, "goal": 10000}},
        "calories": {"burnedTotal": 2800, "burnedActive": 800, "burnedResting": 2000},
        "respiration": {"avgValue": 14},
        "pulseOx": {"avgValue": 96},
    }
    item.update(extra)
    return item


def sleep(day: date, seconds: int = 7 * 3600) -> dict:
    end = datetime(day.year, day.month, day.day, 6, 0)
    return {
        "calendarDate": day.isoformat(),
        "sleepTimeSeconds": seconds,
        "napTimeSeconds": 0,
        "deepSleepSeconds": 5000,
        "lightSleepSeconds": 13000,
        "remSleepSeconds": 6000,
        "awakeSleepSeconds": 1200,
        "awakeCount": 2,
        "sleepStartTimestampGMT": int((end - timedelta(seconds=seconds)).timestamp() * 1000),
        "sleepEndTimestampGMT": int(end.timestamp() * 1000),
        "avgHeartRate": 48.0,
        "avgSleepStress": 15.0,
        "averageRespirationValue": 13.5,
        "sleepWindowConfirmed": True,
    }


def hrv(day: date, last_night: int = 60) -> dict:
    return {
        "calendarDate": day.isoformat(),
        "lastNightAvg": last_night,
        "lastNight5MinHigh": last_night + 20,
        "weeklyAvg": 58,
        "status": "BALANCED",
        "baseline": {"lowUpper": 45, "balancedLow": 50, "balancedUpper": 70},
    }


def activity(
    activity_id: int,
    start_gmt: datetime,
    type_key: str = "running",
    duration_s: float = 3600.0,
    offset_min: int = 60,
    **extra,
) -> dict:
    local = start_gmt + timedelta(minutes=offset_min)
    item = {
        "activityId": activity_id,
        "activityType": {"typeKey": type_key, "typeId": 1},
        "startTimeGMT": start_gmt.strftime("%Y-%m-%d %H:%M:%S"),
        "startTimeLocal": local.strftime("%Y-%m-%d %H:%M:%S"),
        "endTimeGMT": (start_gmt + timedelta(seconds=duration_s)).strftime("%Y-%m-%d %H:%M:%S"),
        "duration": duration_s,
        "movingDuration": duration_s - 30,
        "distance": 10000.0,
        "elevationGain": 120.0,
        "averageHR": 145.0,
        "maxHR": 170.0,
        "activityTrainingLoad": 110.5,
        "calories": 700.0,
    }
    item.update(extra)
    return item


def activity_details(activity_id: int, rpe: int | None = None, feel: int | None = None, **summary):
    """ActivitySummaryDTO with the self-evaluation fields in summaryDTO (omitted when None)."""
    summary_dto = {"trainingEffect": 3.2, "anaerobicTrainingEffect": 1.1, **summary}
    if rpe is not None:
        summary_dto["directWorkoutRpe"] = rpe
    if feel is not None:
        summary_dto["directWorkoutFeel"] = feel
    return {
        "activityId": activity_id,
        "activityTypeDTO": {"typeKey": "running", "typeId": 1},
        "metadataDTO": {"manualActivity": False},
        "summaryDTO": summary_dto,
    }


MESG = Profile["mesg_num"]


def fit_file(
    start_utc: datetime,
    seconds: int = 5,
    serial: int = 3_900_000_001,
    sport: str = "running",
    heart_rate: int = 140,
    speed: float = 3.0,
    sets: list[dict] | None = None,
    file_type: str = "activity",
    product: int = 1,
) -> bytes:
    """A small synthetic FIT activity file, written with the official SDK encoder."""
    start = start_utc.replace(tzinfo=UTC) if start_utc.tzinfo is None else start_utc
    end = start + timedelta(seconds=seconds)
    encoder = Encoder()
    encoder.write_mesg(
        {
            "mesg_num": MESG["FILE_ID"],
            "type": file_type,
            "manufacturer": "garmin",
            "product": product,
            "serial_number": serial,
            "time_created": start,
        }
    )
    for i in range(seconds):
        encoder.write_mesg(
            {
                "mesg_num": MESG["RECORD"],
                "timestamp": start + timedelta(seconds=i),
                "heart_rate": heart_rate,
                "enhanced_speed": speed,
                "cadence": 85,
                "distance": speed * i,
                "enhanced_altitude": 100.0,
                "position_lat": 715_827_882,
                "position_long": 119_304_647,
            }
        )
    for index, s in enumerate(sets or []):
        encoder.write_mesg({"mesg_num": MESG["SET"], "message_index": index, **s})
    encoder.write_mesg(
        {
            "mesg_num": MESG["LAP"],
            "message_index": 0,
            "timestamp": end,
            "start_time": start,
            "total_elapsed_time": float(seconds),
            "total_timer_time": float(seconds),
            "total_distance": speed * seconds,
            "avg_heart_rate": heart_rate,
        }
    )
    encoder.write_mesg(
        {
            "mesg_num": MESG["SESSION"],
            "timestamp": end,
            "start_time": start,
            "sport": sport,
            "total_elapsed_time": float(seconds),
        }
    )
    return encoder.close()


def zipped(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


@dataclass
class FakeGarmin:
    """In-memory stand-in for the Personal API, routed by the spec's paths."""

    summaries: dict[date, dict] = field(default_factory=dict)
    sleeps: dict[date, dict] = field(default_factory=dict)
    hrvs: dict[date, dict] = field(default_factory=dict)
    weights: dict[date, list[dict]] = field(default_factory=dict)  # DateWeightDTO per date
    activities: list[dict] = field(default_factory=list)
    details: dict[int, dict] = field(default_factory=dict)
    workouts: dict[int, list] = field(default_factory=dict)
    files: dict[int, bytes] = field(default_factory=dict)  # zipped original files
    requests: list[httpx.Request] = field(default_factory=list)
    token_status: int = 200
    forced_statuses: list[int] = field(default_factory=list)  # served before normal responses
    forbidden: set[int] = field(default_factory=set)  # activity ids answered with 403

    def fill(self, start: date, end: date, skip: set[date] = frozenset()) -> None:
        day = start
        while day <= end:
            if day not in skip:
                self.summaries[day] = summary(day)
                self.sleeps[day] = sleep(day)
                self.hrvs[day] = hrv(day)
            day += timedelta(days=1)

    @staticmethod
    def _in_range(items: dict[date, dict], start: str, end: str) -> list[dict]:
        lo, hi = date.fromisoformat(start), date.fromisoformat(end)
        return [items[d] for d in sorted(items) if lo <= d <= hi]

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if url == TOKEN_URL:
            if self.token_status != 200:
                return httpx.Response(self.token_status)
            return httpx.Response(200, json={"access_token": FAKE_TOKEN, "expires_in": 86400})
        if self.forced_statuses:
            return httpx.Response(self.forced_statuses.pop(0))
        if request.headers.get("authorization") != f"Bearer {FAKE_TOKEN}":
            return httpx.Response(401)
        path, q = request.url.path, request.url.params
        if (m := re.search(r"/activity/(\d+)", path)) and int(m.group(1)) in self.forbidden:
            return httpx.Response(403)
        if path == "/usersummary-service/v2/dailysummaries":
            data = self._in_range(self.summaries, q["startDate"], q["endDate"])
            return httpx.Response(200, json={"data": data})
        if path == "/sleep-service/sleep/dailySleepSummariesByDate":
            return httpx.Response(
                200, json=self._in_range(self.sleeps, q["startDate"], q["endDate"])
            )
        if m := re.fullmatch(r"/hrv-service/hrv/daily/([\d-]+)/([\d-]+)", path):
            data = self._in_range(self.hrvs, m.group(1), m.group(2))
            return httpx.Response(200, json={"hrvSummaries": data, "userProfilePk": 1})
        if m := re.fullmatch(r"/weight-service/weight/all/([\d-]+)/([\d-]+)", path):
            days = self._in_range(self.weights, m.group(1), m.group(2))
            return httpx.Response(200, json=[w for day in days for w in day])
        if path == "/activitylist-service/activities/search/activities":
            items = sorted(self.activities, key=lambda a: a["startTimeLocal"])
            if "startDate" in q:
                items = [a for a in items if q["startDate"] <= a["startTimeLocal"][:10]]
            if "endDate" in q:
                items = [a for a in items if a["startTimeLocal"][:10] <= q["endDate"]]
            if q.get("sortOrder", "desc").lower() == "desc":
                items.reverse()
            start, limit = int(q.get("start", 0)), int(q.get("limit", 99))
            return httpx.Response(200, json=items[start : start + limit])
        if m := re.fullmatch(r"/activity-service/activity/(\d+)", path):
            found = self.details.get(int(m.group(1)))
            return httpx.Response(200, json=found) if found else httpx.Response(404)
        if m := re.fullmatch(r"/activity-service/activity/(\d+)/workouts", path):
            if int(m.group(1)) not in self.details:
                return httpx.Response(404)
            return httpx.Response(200, json=self.workouts.get(int(m.group(1)), []))
        if m := re.fullmatch(r"/download-service/files/activity/(\d+)", path):
            found = self.files.get(int(m.group(1)))
            if found is None:
                return httpx.Response(404)
            headers = {"content-type": "application/x-zip-compressed"}
            return httpx.Response(200, content=found, headers=headers)
        return httpx.Response(404)

    def http(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


@pytest.fixture
def fake_garmin() -> FakeGarmin:
    return FakeGarmin()


@pytest.fixture
def make_fetcher(settings: Settings):
    """Fetcher wired to a FakeGarmin, with pacing and backoff disabled."""
    catalogs: list[Catalog] = []

    def _make(fake: FakeGarmin, now=None) -> Fetcher:
        catalog = Catalog(settings.catalog_path)
        catalogs.append(catalog)
        token = AccessToken(FAKE_TOKEN, datetime(2100, 1, 1))
        client = GarminClient(fake.http(), token, min_interval_s=0, sleep=lambda _s: None)
        fetcher = Fetcher(client, RawStore(settings.raw_dir), catalog)
        if now is not None:
            fetcher.now = now
        return fetcher

    yield _make
    for catalog in catalogs:
        catalog.close()


@pytest.fixture
def base_url() -> str:
    return BASE_URL
