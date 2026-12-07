"""RSS/Atom fetching into small, sanitised item dicts."""
from __future__ import annotations

import asyncio
import time

import feedparser

from .httpclient import FetchError, Http
from .textutil import clean_text, item_id, parse_timestamp, safe_url


def parse_feed(body: bytes, source: str, now: float | None = None, max_entries: int = 60,
               summary_limit: int = 400) -> list[dict]:
    """Parse feed bytes. Raises FetchError if the body is not a feed at all (HTML page, empty channel with errors)."""
    d = feedparser.parse(body)
    if not d.entries and d.bozo:
        raise FetchError(f"{source}: not a valid feed")
    now = now if now is not None else time.time()
    items = []
    for e in d.entries:
        title = clean_text(e.get("title"), 220)
        url = safe_url(e.get("link"))
        if not title or not url:
            continue
        ts = None
        for field in ("published_parsed", "updated_parsed"):
            ts = parse_timestamp(e.get(field), now)
            if ts:
                break
        if ts is None:
            for field in ("published", "updated", "dc_date", "date"):
                ts = parse_timestamp(e.get(field), now)
                if ts:
                    break
        items.append({
            "id": item_id(url),
            "title": title,
            "url": url,
            "source": source,
            "ts": ts,
            "summary": clean_text(e.get("summary") or e.get("description"), summary_limit),
            "tags": [clean_text(t.get("term"), 40) for t in (e.get("tags") or []) if isinstance(t, dict)][:5],
        })
    # Newest first; undated items last. Cap before returning so a 1,400-entry feed stays small.
    items.sort(key=lambda i: i["ts"] or 0, reverse=True)
    return items[:max_entries]


async def fetch_feed(http: Http, url: str, source: str, **kw) -> list[dict]:
    body = await http.get(url, accept="application/rss+xml, application/atom+xml, application/xml, text/xml, */*;q=0.5")
    # Parsing a large feed is CPU work; keep it off the event loop.
    return await asyncio.to_thread(parse_feed, body, source, **kw)


async def fetch_many(http: Http, feeds: list[dict], concurrency: int = 3, **kw) -> tuple[list[dict], list[dict]]:
    """Fetch several feeds. Returns (items, errors). One broken feed never hides the others."""
    sem = asyncio.Semaphore(concurrency)

    async def one(f: dict):
        async with sem:
            try:
                return f["name"], await fetch_feed(http, f["url"], f["name"], **kw), None
            except FetchError as exc:
                return f["name"], [], str(exc)[:160]
            except Exception as exc:  # noqa: BLE001
                return f["name"], [], f"{type(exc).__name__} parsing {f['name']}"

    results = await asyncio.gather(*(one(f) for f in feeds))
    items, errors = [], []
    for name, got, err in results:
        items.extend(got)
        if err:
            errors.append({"source": name, "error": err})
    return items, errors
