"""HTTP client for Personal API data endpoints: auth header, pacing, and retries.

Rate limits are not documented, so requests are paced and 429/5xx responses are retried
with exponential backoff (honouring Retry-After when present).
"""

from __future__ import annotations

import time
from collections.abc import Callable

import httpx

from coach.ingest.garmin_api.auth import AccessToken, AuthError
from coach.ingest.garmin_api.endpoints import BASE_URL


class GarminApiError(Exception):
    """A data request failed after retries."""


class GarminUnavailable(GarminApiError):
    """Rate limited (429), server errors (5xx) or network errors persisted through all retries.

    Nothing is wrong with the request itself, so a long run can stop and resume later.
    """


class GarminClient:
    def __init__(
        self,
        http: httpx.Client,
        token: AccessToken,
        *,
        max_retries: int = 4,
        backoff_s: float = 2.0,
        min_interval_s: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._http = http
        self._token = token
        self._max_retries = max_retries
        self._backoff_s = backoff_s
        self._min_interval_s = min_interval_s
        self._sleep = sleep
        self._clock = clock
        self._last_request: float | None = None

    def _pace(self) -> None:
        if self._last_request is not None:
            wait = self._min_interval_s - (self._clock() - self._last_request)
            if wait > 0:
                self._sleep(wait)
        self._last_request = self._clock()

    def _retry_delay(self, attempt: int, response: httpx.Response | None) -> float:
        if response is not None:
            retry_after = response.headers.get("retry-after", "")
            if retry_after.isdigit():
                return float(retry_after)
        return self._backoff_s * 2**attempt

    def get(
        self, path: str, params: dict | None = None, accept: tuple[int, ...] = ()
    ) -> httpx.Response:
        """GET with retries. Error statuses listed in `accept` are returned, not raised."""
        # OAuth2 bearer header, per the FAQ's "OAuth2 access tokens"; confirm on first real call.
        headers = {"Authorization": f"Bearer {self._token.value}"}
        for attempt in range(self._max_retries + 1):
            self._pace()
            try:
                response = self._http.get(BASE_URL + path, params=params, headers=headers)
            except httpx.TransportError as exc:
                if attempt == self._max_retries:
                    raise GarminUnavailable(
                        f"Network error for {path}: {type(exc).__name__}"
                    ) from None
                self._sleep(self._retry_delay(attempt, None))
                continue
            if response.status_code in (401, 403) and response.status_code not in accept:
                raise AuthError(
                    f"Garmin refused the request (HTTP {response.status_code}). The access token "
                    "or API key may be invalid or expired: run `coach auth check`."
                )
            if response.status_code == 429 or response.status_code >= 500:
                if attempt == self._max_retries:
                    raise GarminUnavailable(
                        f"HTTP {response.status_code} for {path} after {attempt + 1} attempts."
                    )
                self._sleep(self._retry_delay(attempt, response))
                continue
            if response.is_error and response.status_code not in accept:
                raise GarminApiError(f"HTTP {response.status_code} for {path}.")
            return response
        raise AssertionError("unreachable")
