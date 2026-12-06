import base64
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from coach.ingest.garmin_api.auth import (
    AccessToken,
    AuthError,
    exchange_token,
    load_api_key,
    parse_token_response,
    store_api_key,
)
from coach.ingest.garmin_api.client import GarminApiError, GarminClient
from tests.conftest import FAKE_API_KEY, FAKE_TOKEN

NOW = datetime(2026, 10, 28, 12, 0, tzinfo=UTC)


def _b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


def _synthetic_jwt(exp: datetime) -> str:
    return f"{_b64({'alg': 'none'})}.{_b64({'exp': int(exp.timestamp())})}.c2lnbmF0dXJl"


def _token_endpoint(body: str, content_type: str = "text/plain") -> httpx.Client:
    response = httpx.Response(200, text=body, headers={"content-type": content_type})
    return httpx.Client(transport=httpx.MockTransport(lambda _r: response))


def test_plain_text_opaque_token():
    token = exchange_token(_token_endpoint(f"{FAKE_TOKEN}\n"), FAKE_API_KEY)
    assert token.value == FAKE_TOKEN
    assert token.format == "opaque"


def test_plain_text_jwt_uses_exp_claim():
    exp = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=2)
    token = exchange_token(_token_endpoint(_synthetic_jwt(exp)), FAKE_API_KEY)
    assert token.format == "jwt"
    assert token.expires_at == exp


def test_jwt_expiry_is_capped_at_24_hours():
    exp = datetime.now(UTC) + timedelta(days=30)
    token = exchange_token(_token_endpoint(_synthetic_jwt(exp)), FAKE_API_KEY)
    assert token.expires_at <= datetime.now(UTC) + timedelta(hours=24)


def test_json_body_with_text_content_type():
    body = json.dumps({"access_token": FAKE_TOKEN})
    assert exchange_token(_token_endpoint(body), FAKE_API_KEY).value == FAKE_TOKEN


def test_quoted_json_string_token():
    assert exchange_token(_token_endpoint(json.dumps(FAKE_TOKEN)), FAKE_API_KEY).value == FAKE_TOKEN


def test_unexpected_plain_text_describes_shape_only():
    body = "Something went wrong: secret detail"
    with pytest.raises(AuthError, match="does not look like a token") as excinfo:
        exchange_token(_token_endpoint(body), FAKE_API_KEY)
    message = str(excinfo.value)
    assert "secret" not in message and "wrong" not in message
    assert f"{len(body)} characters" in message


def test_key_round_trip_through_keyring(memory_keyring):
    store_api_key(f"  {FAKE_API_KEY}\n")
    assert load_api_key() == FAKE_API_KEY


def test_missing_key_explains_how_to_set_it(memory_keyring):
    with pytest.raises(AuthError, match="coach auth set-key"):
        load_api_key()


def test_parse_token_variants():
    assert parse_token_response({"access_token": "t", "expires_in": 3600}, NOW).expires_at == (
        NOW + timedelta(hours=1)
    )
    assert parse_token_response({"accessToken": "t"}, NOW).expires_at == NOW + timedelta(hours=24)
    # Never trust a lifetime beyond the documented 24 hours.
    assert parse_token_response({"token": "t", "expiresIn": 10**9}, NOW).expires_at == (
        NOW + timedelta(hours=24)
    )


def test_unknown_token_shape_reports_field_names_not_values():
    with pytest.raises(AuthError) as excinfo:
        parse_token_response({"jwt": "secret-value"}, NOW)
    assert "jwt" in str(excinfo.value)
    assert "secret-value" not in str(excinfo.value)


def test_token_repr_hides_value():
    assert FAKE_TOKEN not in repr(AccessToken(FAKE_TOKEN, NOW))


def test_exchange_sends_api_key_header(fake_garmin):
    token = exchange_token(fake_garmin.http(), FAKE_API_KEY)
    assert token.value == FAKE_TOKEN
    assert fake_garmin.requests[0].headers["authorization"] == f"ApiKey {FAKE_API_KEY}"
    assert fake_garmin.requests[0].method == "POST"


@pytest.mark.parametrize("status", [401, 403])
def test_rejected_key_gives_clear_message(fake_garmin, status):
    fake_garmin.token_status = status
    with pytest.raises(AuthError, match="invalid, deleted, or expired") as excinfo:
        exchange_token(fake_garmin.http(), FAKE_API_KEY)
    assert FAKE_API_KEY not in str(excinfo.value)


def _client(fake, sleeps=None, **kwargs):
    token = AccessToken(FAKE_TOKEN, NOW)
    record = sleeps.append if sleeps is not None else (lambda _s: None)
    return GarminClient(fake.http(), token, min_interval_s=0, sleep=record, **kwargs)


def test_client_sends_bearer_token(fake_garmin):
    _client(fake_garmin).get("/hrv-service/hrv/daily/2026-01-01/2026-01-02")
    assert fake_garmin.requests[0].headers["authorization"] == f"Bearer {FAKE_TOKEN}"


def test_client_retries_429_and_5xx_with_backoff(fake_garmin):
    fake_garmin.forced_statuses = [429, 503]
    sleeps: list[float] = []
    response = _client(fake_garmin, sleeps, backoff_s=1.0).get(
        "/hrv-service/hrv/daily/2026-01-01/2026-01-02"
    )
    assert response.status_code == 200
    assert sleeps == [1.0, 2.0]


def test_client_honours_retry_after():
    responses = iter([httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200)])
    http = httpx.Client(transport=httpx.MockTransport(lambda _r: next(responses)))
    sleeps: list[float] = []
    client = GarminClient(http, AccessToken(FAKE_TOKEN, NOW), min_interval_s=0, sleep=sleeps.append)
    client.get("/x")
    assert sleeps == [7.0]


def test_client_gives_up_after_max_retries(fake_garmin):
    fake_garmin.forced_statuses = [500] * 10
    with pytest.raises(GarminApiError, match="after 3 attempts"):
        _client(fake_garmin, max_retries=2).get("/hrv-service/hrv/daily/2026-01-01/2026-01-02")


def test_client_auth_failure_is_not_retried(fake_garmin):
    fake_garmin.forced_statuses = [401, 200]
    with pytest.raises(AuthError, match="coach auth check"):
        _client(fake_garmin).get("/hrv-service/hrv/daily/2026-01-01/2026-01-02")
    assert len(fake_garmin.requests) == 1


def test_client_paces_requests():
    http = httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(200)))
    sleeps: list[float] = []
    client = GarminClient(
        http,
        AccessToken(FAKE_TOKEN, NOW),
        min_interval_s=0.5,
        sleep=sleeps.append,
        clock=lambda: 100.0,
    )
    client.get("/a")
    client.get("/b")
    assert sleeps == [0.5]
