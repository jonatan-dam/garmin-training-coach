import json
from datetime import date, timedelta

import pytest

from coach.config import REPO_ROOT
from coach.ingest.garmin_api.endpoints import (
    ACTIVITY_ENDPOINTS,
    ACTIVITY_FILE,
    ALL_ENDPOINTS,
    BASE_URL,
    HRV,
    SLEEP,
    date_chunks,
)

SPEC_PATH = REPO_ROOT / "docs" / "garmin" / "personal-api-openapi.json"


@pytest.fixture(scope="module")
def spec() -> dict:
    return json.loads(SPEC_PATH.read_text(encoding="utf-8"))


def test_every_endpoint_exists_in_pinned_spec(spec):
    for endpoint in ALL_ENDPOINTS:
        assert endpoint.path in spec["paths"], endpoint.path
        assert "get" in spec["paths"][endpoint.path], endpoint.path


def test_every_activity_endpoint_exists_in_pinned_spec(spec):
    for endpoint in ACTIVITY_ENDPOINTS:
        operation = spec["paths"][endpoint.path]["get"]
        assert [p["name"] for p in operation["parameters"] if p["in"] == "path"] == [
            "activityId"
        ], endpoint.name
        assert endpoint.request(123) == endpoint.path.replace("{activityId}", "123")


def test_activity_file_is_documented_as_zip(spec):
    content = spec["paths"][ACTIVITY_FILE.path]["get"]["responses"]["200"]["content"]
    assert list(content) == ["application/x-zip-compressed"]
    assert ACTIVITY_FILE.suffix == ".zip"


def test_endpoint_parameters_exist_in_spec(spec):
    for endpoint in ALL_ENDPOINTS:
        names = {p["name"] for p in spec["paths"][endpoint.path]["get"].get("parameters", [])}
        assert {endpoint.start_param, endpoint.end_param} <= names, endpoint.name
    activity_params = {
        p["name"]
        for p in spec["paths"]["/activitylist-service/activities/search/activities"]["get"][
            "parameters"
        ]
    }
    assert {"start", "limit", "sortOrder"} <= activity_params


def test_base_url_is_a_spec_server(spec):
    assert BASE_URL in [server["url"] for server in spec["servers"]]


@pytest.mark.parametrize("days, expected_chunks", [(1, 1), (31, 1), (32, 2), (62, 2), (63, 3)])
def test_chunks_respect_max_range(days, expected_chunks):
    start = date(2026, 1, 1)
    end = start + timedelta(days=days - 1)
    chunks = list(date_chunks(start, end, 31))
    assert len(chunks) == expected_chunks
    assert chunks[0][0] == start and chunks[-1][1] == end
    for (s, e), following in zip(chunks, chunks[1:] + [None], strict=True):
        assert (e - s).days + 1 <= 31
        if following:
            assert following[0] == e + timedelta(days=1)


def test_unbounded_endpoint_uses_one_chunk():
    assert list(date_chunks(date(2020, 1, 1), date(2026, 1, 1), None)) == [
        (date(2020, 1, 1), date(2026, 1, 1))
    ]


def test_reversed_range_is_rejected():
    with pytest.raises(ValueError):
        list(date_chunks(date(2026, 1, 2), date(2026, 1, 1), 31))


def test_request_styles():
    assert HRV.request(date(2026, 1, 1), date(2026, 1, 28)) == (
        "/hrv-service/hrv/daily/2026-01-01/2026-01-28",
        {},
    )
    assert SLEEP.request(date(2026, 1, 1), date(2026, 1, 2)) == (
        SLEEP.path,
        {"startDate": "2026-01-01", "endDate": "2026-01-02"},
    )
