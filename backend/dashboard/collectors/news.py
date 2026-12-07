"""News headlines by category: recent only, duplicates merged, original source links."""
from __future__ import annotations

import time

from ..feeds import fetch_many
from ..config import section_hash
from ..httpclient import FetchError, Http
from ..textutil import title_key


def build_categories(cfg_news: dict, fetched: dict[str, list[dict]], now: float) -> list[dict]:
    per = int(cfg_news.get("per_category", 5))
    max_age = float(cfg_news.get("max_age_hours", 48)) * 3600
    seen_titles: set[str] = set()
    seen_urls: set[str] = set()
    out = []
    for cat in cfg_news.get("category", []):
        pool = []
        for it in fetched.get(cat["id"], []):
            if it["ts"] is None or now - it["ts"] > max_age:   # undated items cannot be shown as "recent"
                continue
            pool.append(it)
        pool.sort(key=lambda i: i["ts"], reverse=True)
        items = []
        for it in pool:
            tk = title_key(it["title"])
            if tk in seen_titles or it["url"] in seen_urls:
                continue
            seen_titles.add(tk)
            seen_urls.add(it["url"])
            items.append({"id": it["id"], "title": it["title"], "url": it["url"], "source": it["source"], "ts": it["ts"]})
            if len(items) >= per:
                break
        out.append({"id": cat["id"], "label": cat["label"], "items": items})
    return out


class NewsCollector:
    name = "news"
    interval = 1800.0
    timeout = 120.0

    def __init__(self, cfg, http: Http):
        self.cfg = cfg.sources.get("news", {})
        self.http = http
        self.config_hash = section_hash(cfg, "news")

    async def fetch(self) -> dict:
        fetched: dict[str, list[dict]] = {}
        errors: list[dict] = []
        total_ok = 0
        for cat in self.cfg.get("category", []):
            items, errs = await fetch_many(self.http, cat["feeds"], concurrency=2)
            fetched[cat["id"]] = items
            errors.extend({**e, "category": cat["id"]} for e in errs)
            total_ok += len(cat["feeds"]) - len(errs)
        if total_ok == 0:
            raise FetchError("no news feed could be read")
        cats = build_categories(self.cfg, fetched, time.time())
        home = [c for c in self.cfg.get("home_categories", []) if any(x["id"] == c for x in cats)] or [c["id"] for c in cats[:2]]
        return {"categories": cats, "errors": errors, "home_categories": home,
                "max_age_hours": float(self.cfg.get("max_age_hours", 48))}
