"""Reader view: fetch one article page and reduce it to plain text blocks.

Untrusted input in, plain text out. Only https, only public addresses (checked before connecting, and the
connection is made to the checked address, so DNS cannot change between check and use). Redirects are followed by
hand so every hop is checked again. Nothing from the page is ever returned as HTML.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import time
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx

from .textutil import clean_text, safe_url

MAX_BYTES = 2 * 1024 * 1024
MAX_HOPS = 3
MAX_BLOCKS = 80
MAX_CHARS = 24000
TIMEOUT = httpx.Timeout(15.0, connect=8.0)
CACHE_TTL = 600.0
CACHE_MAX = 12
USER_AGENT = "personal-dashboard/0.1 (self-hosted reader view)"


class ReaderError(Exception):
    """Message is safe to show in the UI (no URLs, no page text)."""


def is_public(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if getattr(a, "ipv4_mapped", None):
        a = a.ipv4_mapped
    return a.is_global and not a.is_multicast


async def resolve_public(host: str, port: int = 443) -> str:
    """One checked address for host. Every address the name resolves to must be public."""
    try:
        ipaddress.ip_address(host)
        raise ReaderError("address links are not opened")
    except ValueError:
        pass
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise ReaderError("could not look up the site") from None
    addrs = [i[4][0] for i in infos]
    if not addrs or not all(is_public(a) for a in addrs):
        raise ReaderError("the site points to a non-public address; refused")
    return addrs[0]


# ---- text extraction ----

_SKIP = {"script", "style", "noscript", "template", "svg", "iframe", "nav", "header", "footer", "aside", "form",
         "button", "select", "textarea", "figure", "dialog", "menu"}
_BLOCK = {"p": "p", "h1": "h", "h2": "h", "h3": "h", "h4": "h", "li": "li", "blockquote": "q"}
_VOID = {"br", "hr", "img", "input", "meta", "link", "source", "wbr", "area", "base", "col", "embed", "param", "track"}
_MAIN = {"article", "main"}


class _Extract(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.h1 = ""
        self._in_title = False
        self._skip = 0
        self._main = 0
        self._cur: str | None = None
        self._buf: list[str] = []
        self.all: list[tuple[str, str]] = []
        self.main: list[tuple[str, str]] = []
        self._chars = 0

    def handle_starttag(self, tag, attrs):
        if tag in _VOID:
            return
        if tag == "title":
            self._in_title = True
        if tag in _SKIP:
            self._skip += 1
            return
        if self._skip:
            return
        if tag in _MAIN:
            self._main += 1
        if tag in _BLOCK:
            self._flush()
            self._cur = tag

    def handle_endtag(self, tag):
        if tag in _VOID:
            return
        if tag == "title":
            self._in_title = False
        if tag in _SKIP:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if tag in _MAIN:
            self._main = max(0, self._main - 1)
        if tag in _BLOCK:
            self._flush()

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._skip or self._cur is None:
            return
        self._buf.append(data)

    def _flush(self) -> None:
        if self._cur is None:
            return
        kind = _BLOCK[self._cur]
        text = clean_text(" ".join(self._buf), limit=2500)
        self._cur, self._buf = None, []
        if not text:
            return
        if kind == "h" and not self.h1:
            self.h1 = text
        if kind in ("p", "q") and len(text) < 40:
            return
        if kind == "li" and len(text) < 30:
            return
        if kind == "h" and len(text) > 200:
            return
        if self._chars > MAX_CHARS * 3:
            return
        self._chars += len(text)
        self.all.append((kind, text))
        if self._main:
            self.main.append((kind, text))


def extract(html_text: str) -> dict:
    p = _Extract()
    try:
        p.feed(html_text)
        p.close()
    except Exception:  # noqa: BLE001  parser errors on hostile markup must not break the route
        pass
    p._flush()
    blocks = p.main if sum(len(t) for k, t in p.main if k == "p") > 300 else p.all
    out, total, truncated, seen = [], 0, False, set()
    for kind, text in blocks:
        if text in seen:
            continue
        seen.add(text)
        if len(out) >= MAX_BLOCKS or total + len(text) > MAX_CHARS:
            truncated = True
            break
        out.append({"k": kind, "t": text})
        total += len(text)
    title = clean_text(p.title, 200) or p.h1
    return {"title": title, "blocks": out, "truncated": truncated}


_META_CS = re.compile(rb"""<meta[^>]+charset=["']?([\w-]+)""", re.I)


def decode(body: bytes, header_charset: str | None) -> str:
    cs = header_charset
    if not cs:
        m = _META_CS.search(body[:4096])
        cs = m.group(1).decode("ascii", "ignore") if m else "utf-8"
    try:
        return body.decode(cs, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


# ---- fetching ----

class Reader:
    def __init__(self) -> None:
        self._client = httpx.AsyncClient(headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
                                         timeout=TIMEOUT, follow_redirects=False, trust_env=False)
        self._cache: dict[str, tuple[float, dict]] = {}
        self._lock = asyncio.Lock()   # one page at a time: this is a small kiosk, not a crawler

    async def aclose(self) -> None:
        await self._client.aclose()

    async def read(self, url: str) -> dict:
        now = time.time()
        hit = self._cache.get(url)
        if hit and now - hit[0] < CACHE_TTL:
            return hit[1]
        async with self._lock:
            result = await self._fetch(url)
        self._cache[url] = (time.time(), result)
        while len(self._cache) > CACHE_MAX:
            self._cache.pop(min(self._cache, key=lambda k: self._cache[k][0]))
        return result

    async def _fetch(self, url: str) -> dict:
        cur = safe_url(url)
        if not cur:
            raise ReaderError("not a usable web address")
        for _ in range(MAX_HOPS + 1):
            parts = urlsplit(cur)
            if parts.scheme == "http":
                parts = parts._replace(scheme="https")   # always https; no plain-text fetches
            if parts.scheme != "https" or parts.port not in (None, 443) or not parts.hostname:
                raise ReaderError("only https pages on the standard port are opened")
            host = parts.hostname
            ip = await resolve_public(host)
            # Connect to the checked address; keep the real name for the Host header and for TLS (SNI + certificate check).
            target = parts._replace(netloc=f"[{ip}]" if ":" in ip else ip).geturl()
            try:
                async with self._client.stream("GET", target, headers={"Host": host},
                                               extensions={"sni_hostname": host}) as r:
                    if r.status_code in (301, 302, 303, 307, 308):
                        loc = r.headers.get("location")
                        nxt = safe_url(urljoin(parts.geturl(), loc)) if loc else None
                        if not nxt:
                            raise ReaderError("the site redirected somewhere unusable")
                        cur = nxt
                        continue
                    if r.status_code != 200:
                        raise ReaderError(f"the site answered HTTP {r.status_code}")
                    ctype = r.headers.get("content-type", "").lower()
                    if "html" not in ctype:
                        raise ReaderError("not a web page (the file may be a PDF or download)")
                    body = bytearray()
                    async for chunk in r.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_BYTES:
                            raise ReaderError("page is too large")
                    charset = r.charset_encoding
            except ReaderError:
                raise
            except httpx.HTTPError:
                raise ReaderError("could not load the page") from None
            res = extract(decode(bytes(body), charset))
            res.update(host=host, url=parts.geturl(), fetched_at=time.time())
            res["empty"] = not res["blocks"]
            return res
        raise ReaderError("too many redirects")
