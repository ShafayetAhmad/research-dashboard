"""Shared outbound HTTP client: size cap, timeouts, per-host spacing, conditional GET. No personal data in requests."""
from __future__ import annotations

import asyncio
import errno
import time
from urllib.parse import urlsplit

import httpx

USER_AGENT = "personal-dashboard/0.1 (self-hosted feed reader)"
MAX_BYTES = 6 * 1024 * 1024
CACHE_BODY_LIMIT = 300 * 1024
CACHE_TOTAL_LIMIT = 6 * 1024 * 1024


class FetchError(Exception):
    pass


def describe(exc: BaseException) -> str:
    """Class names along the cause chain plus OS error numbers, e.g. 'ConnectError <- gaierror(-2)'.
    Never the message text: messages can carry URLs, and URLs can carry tokens."""
    names, seen, cur = [], set(), exc
    while cur is not None and id(cur) not in seen and len(names) < 5:
        seen.add(id(cur))
        name = type(cur).__name__
        if isinstance(cur, OSError) and cur.errno is not None:
            name += f"({errno.errorcode.get(cur.errno, cur.errno)})"
        names.append(name)
        cur = cur.__cause__ or (None if cur.__suppress_context__ else cur.__context__)
    return " <- ".join(names)


class Http:
    def __init__(self, gaps: dict[str, float] | None = None, default_gap: float = 0.5):
        self._client = httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
            timeout=httpx.Timeout(20.0, connect=10.0),
            follow_redirects=True,
            max_redirects=3,
            limits=httpx.Limits(max_connections=6, max_keepalive_connections=2),
        )
        self._gaps = gaps or {}
        self._default_gap = default_gap
        self._locks: dict[str, asyncio.Lock] = {}
        self._last: dict[str, float] = {}
        self._cache: dict[str, tuple[str | None, str | None, bytes]] = {}
        self._cache_bytes = 0

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _space(self, host: str) -> asyncio.Lock:
        lock = self._locks.setdefault(host, asyncio.Lock())
        await lock.acquire()
        wait = self._gaps.get(host, self._default_gap) - (time.monotonic() - self._last.get(host, 0.0))
        if wait > 0:
            await asyncio.sleep(wait)
        return lock

    async def get(self, url: str, *, params: dict | None = None, accept: str | None = None) -> bytes:
        """GET returning the body. Raises FetchError on non-200, non-http(s) redirect or oversize body."""
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            raise FetchError("unsupported scheme")
        host = parts.netloc
        headers = {"Accept": accept} if accept else {}
        key = url if not params else url + "?" + "&".join(f"{k}={v}" for k, v in sorted(params.items()))
        cached = self._cache.get(key)
        if cached:
            if cached[0]:
                headers["If-None-Match"] = cached[0]
            if cached[1]:
                headers["If-Modified-Since"] = cached[1]
        lock = await self._space(host)
        try:
            async with self._client.stream("GET", url, params=params, headers=headers) as r:
                self._last[host] = time.monotonic()
                if r.status_code == 304 and cached:
                    return cached[2]
                if r.status_code != 200:
                    raise FetchError(f"HTTP {r.status_code} from {host}")
                if urlsplit(str(r.url)).scheme not in ("http", "https"):
                    raise FetchError("redirected to unsupported scheme")
                body = bytearray()
                async for chunk in r.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_BYTES:
                        raise FetchError(f"response from {host} larger than {MAX_BYTES // 1024 // 1024} MB")
                etag, lm = r.headers.get("etag"), r.headers.get("last-modified")
        except httpx.HTTPError as exc:
            self._last[host] = time.monotonic()
            raise FetchError(f"{describe(exc)} contacting {host}") from None
        finally:
            lock.release()
        if (etag or lm) and len(body) <= CACHE_BODY_LIMIT:
            old = len(self._cache[key][2]) if key in self._cache else 0
            if self._cache_bytes - old + len(body) <= CACHE_TOTAL_LIMIT:
                self._cache[key] = (etag, lm, bytes(body))
                self._cache_bytes += len(body) - old
        return bytes(body)
