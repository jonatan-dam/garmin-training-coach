"""API key storage (Windows Credential Manager via keyring) and key → access-token exchange.

Per the Personal API page and FAQ: POST the key to the token endpoint with
``Authorization: ApiKey <key>``; tokens are valid for 24 hours or until the key expires;
there are no refresh tokens. The token response body is not documented. Observed on the first
real call (2026-10-28): HTTP 200 with content type text/plain. Parsing therefore accepts a bare
token string (strictly token-shaped), as well as JSON with common OAuth2 field names. Errors
describe the shape of an unexpected body (length, character classes, field names), never its
contents.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
import keyring

from coach.ingest.garmin_api.endpoints import TOKEN_URL

KEYRING_SERVICE = "coach-garmin-personal-api"
KEYRING_USERNAME = "api-key"
MAX_TOKEN_LIFETIME = timedelta(hours=24)

_TOKEN_FIELDS = ("access_token", "accessToken", "token")
_EXPIRY_FIELDS = ("expires_in", "expiresIn")
# Token-safe characters (base64url, JWT dots, and OAuth2 token68 symbols), at least 20 long.
_PLAIN_TOKEN = re.compile(r"[A-Za-z0-9._~+/=-]{20,}")


class AuthError(Exception):
    """Missing, invalid, or expired credentials. Messages never contain secrets."""


@dataclass(frozen=True)
class AccessToken:
    value: str = field(repr=False)
    expires_at: datetime
    format: str = "json"  # how the token arrived: "json", "jwt", or "opaque"


def store_api_key(api_key: str) -> None:
    api_key = api_key.strip()
    if not api_key:
        raise AuthError("Empty API key; nothing stored.")
    keyring.set_password(KEYRING_SERVICE, KEYRING_USERNAME, api_key)


def load_api_key() -> str:
    api_key = keyring.get_password(KEYRING_SERVICE, KEYRING_USERNAME)
    if not api_key:
        raise AuthError("No Garmin API key stored. Run `coach auth set-key`.")
    return api_key


def parse_token_response(payload: object, now: datetime) -> AccessToken:
    if not isinstance(payload, dict):
        raise AuthError(f"Unexpected token response type: {type(payload).__name__}.")
    token = next((payload[k] for k in _TOKEN_FIELDS if isinstance(payload.get(k), str)), None)
    if not token:
        raise AuthError(
            f"Token response has no recognised token field; fields seen: {sorted(payload)}."
        )
    lifetime = MAX_TOKEN_LIFETIME
    expires_in = next((payload[k] for k in _EXPIRY_FIELDS if k in payload), None)
    if isinstance(expires_in, int | float) and expires_in > 0:
        lifetime = min(timedelta(seconds=expires_in), MAX_TOKEN_LIFETIME)
    return AccessToken(value=token, expires_at=now + lifetime)


def describe_shape(text: str) -> str:
    """Describe a response body without revealing it."""
    classes = [
        name
        for name, pattern in (
            ("letters", r"[A-Za-z]"),
            ("digits", r"[0-9]"),
            ("dots", r"\."),
            ("whitespace", r"\s"),
            ("other symbols", r"[^A-Za-z0-9.\s]"),
        )
        if re.search(pattern, text)
    ]
    lines = len(text.splitlines())
    return f"{len(text)} characters, {lines} line(s), contains: {', '.join(classes) or 'nothing'}"


def _jwt_expiry(token: str) -> datetime | None:
    """`exp` claim of a JWT (seconds since epoch), if the token is one. Not verified: used only
    to know when to fetch a new token."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded))
    except (ValueError, TypeError):
        return None
    exp = claims.get("exp") if isinstance(claims, dict) else None
    return datetime.fromtimestamp(exp, tz=UTC) if isinstance(exp, int | float) else None


def parse_plain_token(text: str, now: datetime) -> AccessToken:
    candidate = text.strip().strip('"')
    if not _PLAIN_TOKEN.fullmatch(candidate):
        raise AuthError(
            f"Token response is plain text but does not look like a token ({describe_shape(text)})."
        )
    exp = _jwt_expiry(candidate)
    if exp is not None:
        return AccessToken(candidate, min(exp, now + MAX_TOKEN_LIFETIME), format="jwt")
    return AccessToken(candidate, now + MAX_TOKEN_LIFETIME, format="opaque")


def exchange_token(http: httpx.Client, api_key: str) -> AccessToken:
    response = http.post(TOKEN_URL, headers={"Authorization": f"ApiKey {api_key}"})
    if response.status_code in (401, 403):
        raise AuthError(
            f"Garmin rejected the API key (HTTP {response.status_code}). It may be invalid, "
            "deleted, or expired: create a new key and run `coach auth set-key`."
        )
    if response.is_error:
        raise AuthError(f"Token exchange failed (HTTP {response.status_code}).")
    now = datetime.now(UTC)
    text = response.text
    try:
        payload = json.loads(text)
    except ValueError:
        return parse_plain_token(text, now)
    if isinstance(payload, str):
        return parse_plain_token(payload, now)
    return parse_token_response(payload, now)
