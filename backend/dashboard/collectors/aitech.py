"""AI and technology developments: lab blogs plus filtered Hacker News."""
from __future__ import annotations

import asyncio
import json
import time

from ..feeds import fetch_many
from ..config import section_hash
from ..httpclient import FetchError, Http
from ..textutil import clean_text, item_id, safe_url

HN = "https://hacker-news.firebaseio.com/v0"


def pick_recent(items: list[dict], now: float, max_age_days: float, per_source: int = 4, limit: int = 30) -> list[dict]:
    """Recent, dated items only; at most `per_source` per source so one prolific blog cannot flood the list."""
    cutoff = now - max_age_days * 86400
    counts: dict[str, int] = {}
    out = []
    for it in sorted((i for i in items if i["ts"] and i["ts"] >= cutoff), key=lambda i: i["ts"], reverse=True):
        if counts.get(it["source"], 0) >= per_source:
            continue
        counts[it["source"]] = counts.get(it["source"], 0) + 1
        out.append({"id": it["id"], "title": it["title"], "url": it["url"], "source": it["source"],
                    "ts": it["ts"], "summary": it["summary"][:240]})
        if len(out) >= limit:
            break
    return out


def parse_hn_item(raw: dict, min_score: int) -> dict | None:
    if not isinstance(raw, dict) or raw.get("type") != "story" or raw.get("dead") or raw.get("deleted"):
        return None
    score, ts, hid = raw.get("score"), raw.get("time"), raw.get("id")
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (score, ts, hid)) or score < min_score:
        return None
    title = clean_text(raw.get("title"), 200)
    discussion = f"https://news.ycombinator.com/item?id={hid}"
    url = safe_url(raw.get("url")) or discussion
    if not title:
        return None
    return {"id": item_id("hn", str(hid)), "title": title, "url": url, "discussion": discussion,
            "source": "Hacker News", "ts": float(ts), "score": score, "comments": raw.get("descendants") if isinstance(raw.get("descendants"), int) else None}


class AiTechCollector:
    name = "aitech"
    interval = 3600.0
    timeout = 120.0

    def __init__(self, cfg, http: Http):
        self.cfg = cfg.sources.get("aitech", {})
        self.http = http
        self.config_hash = section_hash(cfg, "aitech")

    async def _hn(self) -> list[dict]:
        ids = json.loads(await self.http.get(f"{HN}/topstories.json"))
        if not isinstance(ids, list):
            raise FetchError("HN top stories malformed")
        ids = [i for i in ids[: int(self.cfg.get("hn_top_n", 30))] if isinstance(i, int)]
        sem = asyncio.Semaphore(6)

        async def one(i: int):
            async with sem:
                try:
                    return parse_hn_item(json.loads(await self.http.get(f"{HN}/item/{i}.json")), int(self.cfg.get("hn_min_score", 150)))
                except (FetchError, ValueError):
                    return None

        got = [x for x in await asyncio.gather(*(one(i) for i in ids)) if x]
        return sorted(got, key=lambda i: i["score"], reverse=True)

    async def fetch(self) -> dict:
        items, errors = await fetch_many(self.http, self.cfg.get("feeds", []), concurrency=3, max_entries=40)
        hn: list[dict] = []
        try:
            hn = await self._hn()
        except (FetchError, ValueError) as exc:
            errors.append({"source": "Hacker News", "error": str(exc)[:160]})
        if len(errors) >= len(self.cfg.get("feeds", [])) + 1:
            raise FetchError("no AI/tech source could be read")
        now = time.time()
        return {"items": pick_recent(items, now, float(self.cfg.get("max_age_days", 10))), "hn": hn[:10], "errors": errors,
                "hn_min_score": int(self.cfg.get("hn_min_score", 150))}
