"""BibTeX export of saved papers. Fields come from sanitised source data and are escaped for BibTeX."""
from __future__ import annotations

import re
import time

_SPECIAL = {"&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}


def _esc(s: str) -> str:
    s = re.sub(r"[{}\\]", "", s)
    return "".join(_SPECIAL.get(c, c) for c in s)


def _key(p: dict) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", p["id"])[:24] or "paper"


def to_bibtex(papers: list[dict]) -> str:
    out = [f"% Saved papers export, {time.strftime('%Y-%m-%d')}. Fields are as published by the source."]
    for p in papers:
        kind = "article" if p.get("doi") else "misc"
        fields = [("title", p.get("title", "")), ("author", " and ".join(a for a in p.get("authors", []) if a != "et al.")),
                  ("journal" if kind == "article" else "howpublished", p.get("venue") or ""),
                  ("year", time.strftime("%Y", time.gmtime(p["ts"])) if p.get("ts") else ""),
                  ("doi", p.get("doi") or ""), ("eprint", p.get("arxiv_id") or ""),
                  ("archivePrefix", "arXiv" if p.get("arxiv_id") else ""), ("url", p.get("url") or "")]
        body = ",\n".join(f"  {k} = {{{_esc(v)}}}" for k, v in fields if v)
        out.append(f"@{kind}{{{_key(p)},\n{body}\n}}")
    return "\n\n".join(out) + "\n"
