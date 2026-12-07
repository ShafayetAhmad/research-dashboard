"""Google OAuth refresh and a small read-only JSON client for the Calendar, Gmail and Tasks APIs.

Rules this module enforces:
- GET only, HTTPS only, three fixed hosts. A URL for any other host is refused before anything is sent.
- The token endpoint is a constant. Nothing in the credential files can redirect it.
- Access tokens live in memory only. The refresh token file is read, never written, by the backend.
- Error text carries the HTTP status and host, never a URL, token, address or response body.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .httpclient import FetchError, describe

TOKEN_URL = "https://oauth2.googleapis.com/token"
ALLOWED_HOSTS = frozenset({"oauth2.googleapis.com", "www.googleapis.com", "gmail.googleapis.com"})
MAX_BYTES = 2 * 1024 * 1024
SCOPES = (
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/tasks.readonly",
)
EXPIRY_MARGIN = 60.0


class NotConnected(FetchError):
    """No credential files installed. Not an error to alarm about: the card says 'not connected'."""


class SignInNeeded(FetchError):
    """Google refused the stored refresh token (revoked, expired or password changed)."""


def _read_json(path: Path) -> dict:
    try:
        with path.open("rb") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        raise NotConnected("Google not connected") from None
    except (OSError, ValueError):
        raise FetchError("Google credential file unreadable") from None
    if not isinstance(data, dict):
        raise FetchError("Google credential file malformed")
    return data


class GoogleAuth:
    def __init__(self, client_path: Path, token_path: Path, client: httpx.AsyncClient | None = None):
        self.client_path, self.token_path = Path(client_path), Path(token_path)
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=10.0), follow_redirects=False)
        self._owns_client = client is None
        self._access: str | None = None
        self._expires = 0.0

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def connected(self) -> bool:
        return self.client_path.is_file() and self.token_path.is_file()

    def forget(self) -> None:
        self._access, self._expires = None, 0.0

    async def access_token(self) -> str:
        if self._access and time.monotonic() < self._expires - EXPIRY_MARGIN:
            return self._access
        client = _read_json(self.client_path)
        creds = client.get("installed") or client.get("web") or {}
        refresh = _read_json(self.token_path).get("refresh_token")
        cid, secret = creds.get("client_id"), creds.get("client_secret")
        if not (isinstance(cid, str) and isinstance(secret, str) and isinstance(refresh, str) and cid and secret and refresh):
            raise FetchError("Google credential files incomplete")
        try:
            r = await self._client.post(TOKEN_URL, data={
                "client_id": cid, "client_secret": secret, "refresh_token": refresh, "grant_type": "refresh_token"})
        except httpx.HTTPError as exc:
            raise FetchError(f"{describe(exc)} contacting oauth2.googleapis.com") from None
        if r.status_code != 200:
            err = ""
            try:
                err = str(r.json().get("error", ""))
            except ValueError:
                pass
            if err == "invalid_grant":
                raise SignInNeeded("Google: sign in again")
            raise FetchError(f"HTTP {r.status_code} from oauth2.googleapis.com")
        try:
            body = r.json()
            token, ttl = body["access_token"], float(body.get("expires_in", 0))
        except (ValueError, KeyError, TypeError):
            raise FetchError("Google token response malformed") from None
        if not isinstance(token, str) or not token or not (60 <= ttl <= 86400):
            raise FetchError("Google token response malformed")
        self._access, self._expires = token, time.monotonic() + ttl
        return token


class GoogleApi:
    def __init__(self, auth: GoogleAuth, client: httpx.AsyncClient | None = None):
        self.auth = auth
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=10.0), follow_redirects=False,
                                                   limits=httpx.Limits(max_connections=3, max_keepalive_connections=1))
        self._owns_client = client is None

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
        await self.auth.aclose()

    async def get_json(self, url: str, params: dict | None = None) -> dict:
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.netloc not in ALLOWED_HOSTS:
            raise FetchError("refused: not an allowed Google host")
        for attempt in (1, 2):
            token = await self.auth.access_token()
            try:
                async with self._client.stream("GET", url, params=params, headers={
                        "Authorization": f"Bearer {token}", "Accept": "application/json"}) as r:
                    if r.status_code == 401 and attempt == 1:
                        self.auth.forget()      # token revoked early or clock skew: refresh once and retry
                        continue
                    if r.status_code != 200:
                        raise FetchError(f"HTTP {r.status_code} from {parts.netloc}")
                    body = bytearray()
                    async for chunk in r.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_BYTES:
                            raise FetchError(f"response from {parts.netloc} larger than 2 MB")
            except httpx.HTTPError as exc:
                raise FetchError(f"{describe(exc)} contacting {parts.netloc}") from None
            try:
                data = json.loads(body)
            except ValueError:
                raise FetchError(f"response from {parts.netloc} is not JSON") from None
            if not isinstance(data, dict):
                raise FetchError(f"response from {parts.netloc} has an unexpected shape")
            return data
        raise FetchError(f"HTTP 401 from {parts.netloc}")
