"""Academic opportunities. A deadline is shown only when the source states one; the feeds used here do not,
so every item says so and links to the original page."""
from __future__ import annotations

import re
import time

from ..feeds import fetch_many
from ..config import section_hash
from ..httpclient import FetchError, Http
from ..ranking import Topics, score_item

_EVENT_DATES = re.compile(r"\[([A-Z][a-z]{2} \d{1,2}, \d{4}(?: - [A-Z][a-z]{2} \d{1,2}, \d{4})?)\]")
_LOCATION = re.compile(r"\[([^\[\]]{2,80})\]\s*\[[A-Z][a-z]{2} \d")
_ELIGIBILITY = re.compile(r"((?:You|Applicants?|Candidates?)\s+(?:must|should|need)[^.]{10,200}\.)")


def shape(item: dict, kind: str) -> dict:
    text = item["summary"]
    out = {"id": item["id"], "title": item["title"], "url": item["url"], "source": item["source"], "kind": kind,
           "ts": item["ts"], "summary": text[:300], "deadline": None, "deadline_note": "Not stated in the feed. Check the source page.",
           "abstract": text}
    if kind == "cfp":
        m = _EVENT_DATES.search(text)
        out["event_dates"] = m.group(1) if m else None
        loc = _LOCATION.search(text)
        out["location"] = loc.group(1) if loc else None
    e = _ELIGIBILITY.search(text)
    out["eligibility"] = e.group(1) if e else None   # quoted from the source, never inferred
    return out


class OpportunitiesCollector:
    name = "opportunities"
    interval = 6 * 3600.0
    timeout = 90.0

    def __init__(self, cfg, http: Http):
        self.feeds = cfg.sources.get("opportunities", {}).get("feeds", [])
        self.topics = Topics(cfg.topics)
        self.http = http
        self.config_hash = section_hash(cfg, "opportunities", with_topics=True)

    async def fetch(self) -> dict:
        items, errors = [], []
        for f in self.feeds:
            got, errs = await fetch_many(self.http, [f], concurrency=1, max_entries=40, summary_limit=500)
            want = f.get("require_tag")
            if want:   # some feeds mix newsletters with job posts; keep only entries carrying the wanted tag
                got = [i for i in got if want in i.get("tags", [])]
            items.extend(shape(i, f.get("kind", "other")) for i in got)
            errors.extend(errs)
        if self.feeds and len(errors) == len(self.feeds):
            raise FetchError("no opportunity source could be read")
        now = time.time()
        for i in items:
            score_item(i, self.topics, now)
            if i["ts"] is None:
                i["score"] = i.get("score", 0)
        # Relevant first; the rest by recency. Items are never hidden for lack of a keyword match.
        items.sort(key=lambda i: (i["score"], i["ts"] or 0), reverse=True)
        for i in items:
            i.pop("abstract", None)
        return {"items": items[:30], "errors": errors}
