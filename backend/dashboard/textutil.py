"""Sanitising and normalising untrusted text, URLs and dates from feeds and APIs."""
from __future__ import annotations

import calendar
import hashlib
import html
import re
import time
from html.parser import HTMLParser
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


_WS = re.compile(r"\s+")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f​-‏‪-‮⁦-⁩]")
_TRACKING = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid", "ocid", "at_medium", "at_campaign"}


class _Stripper(HTMLParser):
    """Keeps only the text of an HTML fragment. Tags, comments and the content of script/style are dropped.
    Text comes back HTML-escaped (like nh3 did), so the caller decodes entities exactly once.
    (Replaces nh3, whose Debian build 0.2.18 leaks a few hundred bytes on every call.)"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.out.append(html.escape(data, quote=False))


def _strip_tags(raw: str) -> str:
    p = _Stripper()
    p.feed(raw)
    p.close()
    return "".join(p.out)


def clean_text(raw: object, limit: int = 400) -> str:
    """Plain text from possibly-HTML input. All tags removed, entities decoded, control and bidi characters dropped.
    The result is only ever rendered with textContent, so this is defence in depth, not the only barrier."""
    if raw is None:
        return ""
    s = _strip_tags(str(raw))                         # strips every tag; drops script/style content
    s = html.unescape(s)
    s = _strip_tags(s)                                 # second pass: decoded entities must not reintroduce markup
    s = html.unescape(s).replace("<", "‹").replace(">", "›")
    s = _CTRL.sub("", s)
    s = _WS.sub(" ", s).strip()
    if len(s) > limit:
        s = s[: limit - 1].rstrip() + "…"
    return s


def safe_url(raw: object) -> str | None:
    """Only absolute http(s) URLs of sane length; tracking parameters removed. Anything else becomes None."""
    if not isinstance(raw, str):
        return None
    raw = raw.strip()
    if not raw or len(raw) > 2048 or any(c.isspace() or ord(c) < 32 for c in raw):
        return None
    try:
        parts = urlsplit(raw)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc or "@" in parts.netloc:
        return None
    q = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() not in _TRACKING])
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path or "/", q, ""))


def title_key(title: str) -> str:
    """Normalised key for duplicate detection."""
    return re.sub(r"[^a-z0-9]+", "", title.lower())[:120]


def item_id(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]


def parse_timestamp(value: object, now: float | None = None, allow_future_days: float = 1.0) -> float | None:
    """Epoch seconds from a struct_time, an RFC 2822 / ISO 8601 string, or None. Dates more than
    `allow_future_days` in the future are treated as unknown (a bad feed must not pin items to the top)."""
    now = now if now is not None else time.time()
    ts: float | None = None
    if isinstance(value, time.struct_time):
        ts = float(calendar.timegm(value))
    elif isinstance(value, str):
        s = _WS.sub("", value) if re.match(r"^\d{4}-\d\d-\d\d\s*T", value.strip()) else value.strip()
        if s:
            try:
                dt = parsedate_to_datetime(s)
            except (TypeError, ValueError, IndexError):
                dt = None
            if dt is None:
                try:
                    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
                except ValueError:
                    dt = None
            if dt is not None:
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                ts = dt.timestamp()
    if ts is None or ts > now + allow_future_days * 86400 or ts < 946684800:  # before 2000: junk
        return None
    return ts
