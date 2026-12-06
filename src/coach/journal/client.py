"""Pull journal entries from the phone app's Worker, authenticated with a Cloudflare Access
service token.

A service token is a client ID + secret pair that Cloudflare Access accepts in the
``CF-Access-Client-Id`` / ``CF-Access-Client-Secret`` headers instead of a human login. Both
are kept in Windows Credential Manager (like the Garmin key, D8). Access answers a rejected
token with 401/403 or a redirect to its login page, so redirects are never followed.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import httpx
import keyring

KEYRING_SERVICE = "coach-journal-app"
ENTRIES_PATH = "/api/entries"
SNAPSHOT_PATH = "/api/snapshot"
PAGE_SIZE = 500


class JournalError(Exception):
    """Sync failed. Messages never contain secrets."""


@dataclass(frozen=True)
class ServiceToken:
    client_id: str
    client_secret: str = field(repr=False)


def store_service_token(client_id: str, client_secret: str) -> None:
    client_id, client_secret = client_id.strip(), client_secret.strip()
    if not client_id or not client_secret:
        raise JournalError("Empty client ID or secret; nothing stored.")
    keyring.set_password(KEYRING_SERVICE, "client-id", client_id)
    keyring.set_password(KEYRING_SERVICE, "client-secret", client_secret)


def load_service_token() -> ServiceToken:
    client_id = keyring.get_password(KEYRING_SERVICE, "client-id")
    client_secret = keyring.get_password(KEYRING_SERVICE, "client-secret")
    if not client_id or not client_secret:
        raise JournalError("No journal service token stored. Run `coach journal set-token`.")
    return ServiceToken(client_id, client_secret)


class JournalClient:
    def __init__(self, http: httpx.Client, base_url: str, token: ServiceToken):
        self._http = http
        self._base_url = base_url.rstrip("/")
        self._token = token

    def _headers(self) -> dict[str, str]:
        return {
            "CF-Access-Client-Id": self._token.client_id,
            "CF-Access-Client-Secret": self._token.client_secret,
        }

    def entries_page(self, since: int) -> httpx.Response:
        return self._send(
            "GET",
            ENTRIES_PATH,
            params={"since": since, "limit": PAGE_SIZE},
            headers=self._headers(),
        )

    def put_snapshot(self, body: bytes) -> httpx.Response:
        """Replace the phone snapshot (one per user on the Worker)."""
        headers = {**self._headers(), "Content-Type": "application/json"}
        return self._send("PUT", SNAPSHOT_PATH, content=body, headers=headers)

    def _send(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            response = self._http.request(
                method, self._base_url + path, follow_redirects=False, **kwargs
            )
        except httpx.TransportError as exc:
            raise JournalError(
                f"Network error reaching the journal app: {type(exc).__name__}"
            ) from None
        if response.status_code in (401, 403) or response.is_redirect:
            raise JournalError(
                f"The journal app refused the service token (HTTP {response.status_code}). "
                "It may be invalid, expired, or not allowed by the Access policy: create a new "
                "one and run `coach journal set-token`."
            )
        if response.is_error:
            raise JournalError(f"Journal app returned HTTP {response.status_code}.")
        return response
