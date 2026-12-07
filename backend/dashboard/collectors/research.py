"""Research intelligence: arXiv, OpenAlex, Crossref (journals listed in sources.toml), Hugging Face daily papers.

Everything shown is source text (title, authors, abstract as published). Nothing is AI-generated.
"""
from __future__ import annotations

import json
import re
import time
from datetime import date, timedelta
from urllib.parse import urlsplit

import feedparser

from ..config import section_hash
from ..httpclient import FetchError, Http
from ..ranking import Topics, dedupe, score_item
from ..textutil import clean_text, item_id, parse_timestamp, safe_url

_ARXIV_ID = re.compile(r"^\d{4}\.\d{4,5}$")
_DOI = re.compile(r"^10\.\d{4,9}/\S{1,200}$")
ABSTRACT_LIMIT = 700


def _authors(names, n: int = 4) -> list[str]:
    out = [clean_text(x, 80) for x in names if x]
    out = [x for x in out if x]
    return out[:n] + (["et al."] if len(out) > n else [])


def _norm_doi(raw) -> str | None:
    if not isinstance(raw, str):
        return None
    d = re.sub(r"^https?://(dx\.)?doi\.org/", "", raw.strip(), flags=re.I)
    return d.lower() if _DOI.match(d) else None


def parse_arxiv(body: bytes, now: float | None = None) -> list[dict]:
    d = feedparser.parse(body)
    if not d.entries and d.bozo:
        raise FetchError("arXiv: not a valid feed")
    items = []
    for e in d.entries:
        m = re.search(r"arxiv\.org/abs/(\d{4}\.\d{4,5})", e.get("id", ""))
        aid = m.group(1) if m and _ARXIV_ID.match(m.group(1)) else None
        title, url = clean_text(e.get("title"), 240), safe_url(e.get("id"))
        if not aid or not title or not url:
            continue
        items.append({
            "id": item_id("arxiv", aid), "title": title, "url": f"https://arxiv.org/abs/{aid}", "source": "arXiv",
            "venue": "arXiv preprint", "arxiv_id": aid, "authors": _authors(a.get("name") for a in e.get("authors", [])),
            "abstract": clean_text(e.get("summary"), ABSTRACT_LIMIT), "ts": parse_timestamp(e.get("published"), now),
        })
    return items


def _inverted_abstract(idx) -> str:
    if not isinstance(idx, dict):
        return ""
    words: list[tuple[int, str]] = []
    for w, positions in idx.items():
        if isinstance(positions, list):
            words.extend((p, w) for p in positions if isinstance(p, int) and 0 <= p < 5000)
    return " ".join(w for _, w in sorted(words))


def parse_openalex(raw: dict, now: float | None = None) -> list[dict]:
    items = []
    for w in raw.get("results", []) if isinstance(raw, dict) else []:
        title = clean_text(w.get("title"), 240)
        doi = _norm_doi(w.get("doi"))
        loc = w.get("primary_location") or {}
        url = safe_url(f"https://doi.org/{doi}") if doi else safe_url(loc.get("landing_page_url"))
        if not title or not url:
            continue
        venue = clean_text(((loc.get("source") or {}).get("display_name")), 120) or None
        items.append({
            "id": item_id("openalex", doi or url), "title": title, "url": url, "source": "OpenAlex", "venue": venue,
            "doi": doi, "authors": _authors(((a.get("author") or {}).get("display_name")) for a in (w.get("authorships") or [])),
            "abstract": clean_text(_inverted_abstract(w.get("abstract_inverted_index")), ABSTRACT_LIMIT),
            "ts": parse_timestamp(w.get("publication_date"), now),
        })
    return items


def parse_crossref(raw: dict, journal: dict, now: float | None = None) -> list[dict]:
    items = []
    for w in (raw.get("message", {}).get("items", []) if isinstance(raw, dict) else []):
        title = clean_text((w.get("title") or [""])[0], 240)
        doi = _norm_doi(w.get("DOI"))
        if not title or not doi:
            continue
        names = [f"{a.get('given', '')} {a.get('family', '')}".strip() for a in (w.get("author") or [])]
        created = (w.get("created") or {}).get("date-time")
        items.append({
            "id": item_id("crossref", doi), "title": title, "url": f"https://doi.org/{doi}", "source": "Crossref",
            "venue": journal["name"], "doi": doi, "authors": _authors(names),
            "abstract": clean_text(w.get("abstract"), ABSTRACT_LIMIT), "ts": parse_timestamp(created, now),
            "prior": int(journal.get("prior", 0)),
        })
    return items


def parse_hf_daily(raw, now: float | None = None) -> list[dict]:
    items = []
    for entry in raw if isinstance(raw, list) else []:
        p = entry.get("paper") if isinstance(entry, dict) else None
        if not isinstance(p, dict) or not isinstance(p.get("id"), str) or not _ARXIV_ID.match(p["id"]):
            continue
        title = clean_text(p.get("title"), 240)
        if not title:
            continue
        items.append({
            "id": item_id("arxiv", p["id"]), "title": title, "url": f"https://arxiv.org/abs/{p['id']}",
            "source": "Hugging Face Daily Papers", "venue": "arXiv preprint", "arxiv_id": p["id"],
            "authors": _authors(a.get("name") for a in (p.get("authors") or []) if isinstance(a, dict)),
            "abstract": clean_text(p.get("summary"), ABSTRACT_LIMIT), "ts": parse_timestamp(p.get("publishedAt"), now),
            "hf_link": f"https://huggingface.co/papers/{p['id']}",
        })
    return items


class ResearchCollector:
    name = "research"
    interval = 3600.0
    timeout = 240.0

    def __init__(self, cfg, http: Http):
        self.cfg = cfg.sources.get("research", {})
        self.topics = Topics(cfg.topics)
        self.http = http
        self.config_hash = section_hash(cfg, "research", with_topics=True)

    async def fetch(self) -> dict:
        now = time.time()
        days_back = int(self.cfg.get("days_back", 30))
        items: list[dict] = []
        errors: list[dict] = []
        attempted = 0

        async def attempt(label: str, coro):
            nonlocal attempted
            attempted += 1
            try:
                items.extend(await coro)
            except (FetchError, ValueError, KeyError) as exc:
                errors.append({"source": label, "error": str(exc)[:160]})

        async def arxiv(q: str):
            body = await self.http.get("https://export.arxiv.org/api/query", params={
                "search_query": q, "sortBy": "submittedDate", "sortOrder": "descending", "max_results": 15})
            return parse_arxiv(body, now)

        async def openalex(q: str):
            today = date.today()
            body = await self.http.get("https://api.openalex.org/works", params={
                "search": q, "per-page": 15, "sort": "publication_date:desc",
                "filter": f"from_publication_date:{today - timedelta(days=days_back)},to_publication_date:{today},language:en",
                "select": "id,title,publication_date,doi,primary_location,authorships,abstract_inverted_index"})
            return parse_openalex(json.loads(body), now)

        async def crossref(j: dict):
            body = await self.http.get(f"https://api.crossref.org/journals/{j['issn']}/works", params={
                "rows": 10, "sort": "created", "order": "desc",
                "select": "DOI,title,author,created,abstract"})
            return parse_crossref(json.loads(body), j, now)

        async def hf():
            return parse_hf_daily(json.loads(await self.http.get("https://huggingface.co/api/daily_papers")), now)

        for name, q in self.topics.arxiv_queries():
            await attempt(f"arXiv: {name}", arxiv(q))
        for q in self.cfg.get("openalex_queries", []):
            await attempt(f"OpenAlex: {q}", openalex(q))
        for j in self.cfg.get("crossref_journals", []):
            await attempt(f"Crossref: {j['name']}", crossref(j))
        await attempt("Hugging Face Daily Papers", hf())

        if attempted and len(errors) == attempted:
            raise FetchError("no research source could be read")

        cutoff = now - days_back * 86400
        recent = [i for i in items if i["ts"] and i["ts"] >= cutoff]
        ranked = [score_item(i, self.topics, now) for i in dedupe(recent)]
        ranked = [i for i in ranked if i["score"] >= 5]  # drop items with no topical signal at all
        ranked.sort(key=lambda i: i["score"], reverse=True)
        for i in ranked:
            i.pop("prior", None)
        return {"items": ranked[:40], "errors": errors, "candidates": len(recent),
                "note": "Titles, authors and abstracts are source text. Ranking is keyword-based; no AI summaries."}
