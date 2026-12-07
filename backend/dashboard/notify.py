"""Send one link to your other devices through ntfy (push notification, tap to open).

The topic name is the only secret (anyone who knows it can read and post), so it lives in a mode-600 file and is never
logged, returned or put in an error message. Only links the backend itself holds (feed and paper items) are sent.
"""
from __future__ import annotations

import re
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .textutil import clean_text, safe_url

TOPIC_FILE = "ntfy_topic"
TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
LIMIT_PER_HOUR = 30


class NotifyError(Exception):
    """Message is safe to show in the UI."""


class Notifier:
    def __init__(self, state_dir: Path, server: str = "https://ntfy.sh", client: httpx.AsyncClient | None = None):
        self._file = Path(state_dir) / TOPIC_FILE
        self._server = server.rstrip("/")
        parts = urlsplit(self._server)
        if parts.scheme != "https" or not parts.hostname:
            raise ValueError("notify.server must be an https URL")
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=6.0), trust_env=False, follow_redirects=False)
        self._sent: deque[float] = deque()

    async def aclose(self) -> None:
        await self._client.aclose()

    def topic(self) -> str | None:
        try:
            t = self._file.read_text().strip()
        except OSError:
            return None
        return t if TOPIC_RE.match(t) else None

    def configured(self) -> bool:
        return self.topic() is not None

    async def send(self, title: str, url: str) -> None:
        topic = self.topic()
        if topic is None:
            raise NotifyError("sending is not set up yet")
        link = safe_url(url)
        if not link:
            raise NotifyError("not a usable web address")
        now = time.time()
        while self._sent and now - self._sent[0] > 3600:
            self._sent.popleft()
        if len(self._sent) >= LIMIT_PER_HOUR:
            raise NotifyError("too many links sent in the last hour")
        payload = {"topic": topic, "title": clean_text(title, 120) or "Link from the dashboard",
                   "message": urlsplit(link).hostname or "", "click": link, "tags": ["link"]}
        try:
            r = await self._client.post(self._server, json=payload)
        except httpx.HTTPError:
            raise NotifyError("could not reach the notification service") from None
        if r.status_code != 200:
            raise NotifyError(f"the notification service answered HTTP {r.status_code}")
        self._sent.append(now)
