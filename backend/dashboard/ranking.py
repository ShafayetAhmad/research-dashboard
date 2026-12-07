"""Keyword-tier relevance ranking and duplicate merging for research items.

The score is transparent: tier weight of the best matching topic + a small bonus per extra keyword hit +
recency. Items from a curated venue can carry a `prior`. Nothing here is a model or an AI summary.
"""
from __future__ import annotations

import re
import time

from .textutil import title_key


class Topics:
    def __init__(self, topics_cfg: dict):
        w = topics_cfg.get("tier_weights", {})
        self.weights = {1: w.get("t1", 100), 2: w.get("t2", 50), 3: w.get("t3", 25)}
        ai = [k.lower() for k in topics_cfg.get("ai_signal", {}).get("keywords", [])]
        self.ai_pats = [re.compile(r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])") for k in ai]
        self.topics = []
        for t in topics_cfg.get("topic", []):
            kws = [k.lower() for k in t.get("keywords", [])]
            pats = [re.compile(r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])") for k in kws]
            self.topics.append({"name": t["name"], "tier": int(t["tier"]), "kws": kws, "pats": pats,
                                "arxiv": t.get("arxiv"), "needs_ai": bool(t.get("needs_ai", False)),
                                "ctx": [re.compile(r"(?<![a-z0-9])" + re.escape(c.lower())) for c in t.get("needs_context", [])]})

    def arxiv_queries(self) -> list[tuple[str, str]]:
        return [(t["name"], t["arxiv"]) for t in self.topics if t["arxiv"]]

    def match(self, text: str) -> tuple[int | None, list[str], list[str]]:
        """Return (best tier, matched keywords, matched topic names)."""
        text = text.lower()
        ai_hit = any(p.search(text) for p in self.ai_pats)
        best, kws, names = None, [], []
        for t in self.topics:
            hit = [k for k, p in zip(t["kws"], t["pats"]) if p.search(text)]
            if hit:
                tier = t["tier"]
                if t["needs_ai"] and not ai_hit:
                    tier = min(3, tier + 1)           # domain keyword without an AI signal: demote one tier
                if t["ctx"] and not any(p.search(text) for p in t["ctx"]):
                    tier = min(3, tier + 1)           # required context (needs_context) missing: demote again
                kws.extend(hit)
                names.append(t["name"])
                best = tier if best is None else min(best, tier)
        return best, sorted(set(kws)), names


def score_item(item: dict, topics: Topics, now: float | None = None) -> dict:
    now = now if now is not None else time.time()
    tier, kws, names = topics.match(f"{item.get('title', '')} {item.get('abstract', '')}")
    base = topics.weights.get(tier, 0) if tier else 0
    base = max(base, item.get("prior", 0))
    age_days = max(0.0, (now - item["ts"]) / 86400) if item.get("ts") else 30.0
    recency = max(0.0, 20.0 - age_days)
    bonus = min(5, len(kws)) * 5
    item["tier"] = tier
    item["matched"] = kws[:6]
    item["topics"] = names
    item["score"] = round(base + bonus + recency if base else recency * 0.1, 1)
    return item


def _keys(it: dict) -> list[str]:
    tk = title_key(it["title"])
    return [k for k in (f"doi:{it['doi'].lower()}" if it.get("doi") else None,
                        f"arxiv:{it['arxiv_id']}" if it.get("arxiv_id") else None,
                        f"t:{tk}" if len(tk) > 20 else None) if k]


def dedupe(items: list[dict]) -> list[dict]:
    """Merge duplicates by DOI, arXiv id or normalised title. The first item wins; missing fields are filled
    from later duplicates and the other source names are listed in `also`."""
    index: dict[str, dict] = {}
    out: list[dict] = []
    for it in items:
        keys = _keys(it)
        existing = next((index[k] for k in keys if k in index), None)
        if existing is None:
            it.setdefault("also", [])
            out.append(it)
            target = it
        else:
            target = existing
            if it["source"] != existing["source"] and it["source"] not in existing["also"]:
                existing["also"].append(it["source"])
            for f in ("doi", "arxiv_id", "authors", "venue"):
                if not existing.get(f) and it.get(f):
                    existing[f] = it[f]
            if len(it.get("abstract", "")) > len(existing.get("abstract", "")):
                existing["abstract"] = it["abstract"]
            existing["prior"] = max(existing.get("prior", 0), it.get("prior", 0))
        for k in keys:
            index.setdefault(k, target)
    return out
