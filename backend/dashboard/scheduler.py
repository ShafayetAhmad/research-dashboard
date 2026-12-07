"""Collector scheduling, exponential backoff and the freshness model.

A collector is an object with: name, interval (seconds), and `async fetch() -> dict`.
Results are stored with the real time they were obtained. Nothing is ever invented:
if a collector has never succeeded, its status is "unavailable" and its data is None.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Protocol

from .store import Store

log = logging.getLogger("dashboard.scheduler")

FETCH_TIMEOUT = 30.0
BACKOFF_BASE = 60.0
BACKOFF_CAP = 3600.0
STARTUP_RETRY_CAP = 30.0   # a restart never inherits more than this from the previous process's back-off
STALE_AFTER = 2.0       # x interval
UNAVAILABLE_AFTER = 6.0  # x interval


class Collector(Protocol):
    name: str
    interval: float

    async def fetch(self) -> dict: ...


def backoff_delay(fail_count: int, rng: Callable[[], float] = random.random, interval: float | None = None) -> float:
    """1 min, 2, 4 ... capped at 1 h, with +-20 % jitter. fail_count >= 1.
    With `interval`, the cap is that source's normal interval (never below BACKOFF_BASE): a failing source is never
    retried less often than a healthy one, so a 30-minute feed recovers within 30 minutes, not after an hour."""
    cap = BACKOFF_CAP if interval is None else min(BACKOFF_CAP, max(BACKOFF_BASE, interval))
    base = min(cap, BACKOFF_BASE * (2 ** max(0, fail_count - 1)))
    return base * (0.8 + 0.4 * rng())


def freshness(updated_at: float | None, interval: float, now: float | None = None) -> str:
    """fresh | stale | unavailable. Never-updated sources are unavailable."""
    if updated_at is None:
        return "unavailable"
    age = (now if now is not None else time.time()) - updated_at
    if age <= STALE_AFTER * interval:
        return "fresh"
    if age <= UNAVAILABLE_AFTER * interval:
        return "stale"
    return "unavailable"


def safe_error(exc: BaseException) -> str:
    """Short error text for the UI/DB. Type name plus a trimmed message; no URLs (may hold tokens)."""
    msg = str(exc).split("\n", 1)[0]
    msg = " ".join(w if "://" not in w else "<url>" for w in msg.split())
    return f"{type(exc).__name__}: {msg}"[:200]


@dataclass
class Registered:
    collector: Collector
    task: asyncio.Task | None = None


class Scheduler:
    def __init__(self, store: Store):
        self.store = store
        self._items: dict[str, Registered] = {}
        self._stop = asyncio.Event()

    def register(self, collector: Collector) -> None:
        self._items[collector.name] = Registered(collector)

    @property
    def collectors(self) -> dict[str, Collector]:
        return {n: r.collector for n, r in self._items.items()}

    async def start(self) -> None:
        for name, item in self._items.items():
            item.task = asyncio.create_task(self._run(item.collector), name=f"collector:{name}")

    async def stop(self) -> None:
        self._stop.set()
        for item in self._items.values():
            if item.task:
                item.task.cancel()
        await asyncio.gather(*(i.task for i in self._items.values() if i.task), return_exceptions=True)

    async def run_once(self, collector: Collector) -> bool:
        """One attempt. Returns True on success. Used by the loop and by tests."""
        name = collector.name
        prev = self.store.load_source(name)
        fails = prev["fail_count"] if prev else 0
        try:
            payload = await asyncio.wait_for(collector.fetch(), getattr(collector, "timeout", FETCH_TIMEOUT))
            if not isinstance(payload, dict):
                raise TypeError("collector must return a dict")
            cfg_hash = getattr(collector, "config_hash", None)
            if cfg_hash:
                payload["_cfg"] = cfg_hash   # lets a restart notice that the ranking/source config changed
            self.store.save_success(name, payload)
            return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a failing source must never kill the loop
            fails += 1
            self.store.save_failure(name, safe_error(exc), fails)
            log.warning("collector %s failed (%d in a row): %s", name, fails, safe_error(exc))
            return False

    def startup_delay(self, collector: Collector, now: float | None = None) -> float:
        """Seconds to wait before the first fetch after a (re)start.
        A source that is still fresh waits out its interval. A source that was failing does NOT inherit the previous
        process's long back-off (up to an hour): a restart is a good moment to retry, so it waits at most STARTUP_RETRY_CAP.
        If that retry fails, the normal back-off resumes."""
        now = now if now is not None else time.time()
        prev = self.store.load_source(collector.name)
        delay = 0.0
        if prev and prev["updated_at"]:
            delay = max(0.0, prev["updated_at"] + collector.interval - now)
        want = getattr(collector, "config_hash", None)
        if want and prev and (prev.get("payload") or {}).get("_cfg") != want:
            return 0.0    # config changed since the stored data was produced: refetch now
        if prev and prev["fail_count"]:
            delay = max(delay, min(backoff_delay(prev["fail_count"], interval=collector.interval), STARTUP_RETRY_CAP))
        return delay

    async def _run(self, collector: Collector) -> None:
        # Resume from persisted state so a restart does not hammer sources.
        delay = self.startup_delay(collector)
        await asyncio.sleep(delay + random.random() * 2)  # small spread so sources don't fire together
        while not self._stop.is_set():
            ok = await self.run_once(collector)
            if ok:
                wait = collector.interval
            else:
                rec = self.store.load_source(collector.name)
                wait = backoff_delay(rec["fail_count"] if rec else 1, interval=collector.interval)
            await asyncio.sleep(wait)

    def snapshot(self, now: float | None = None) -> dict:
        now = now if now is not None else time.time()
        out: dict[str, dict] = {}
        for name, item in self._items.items():
            c = item.collector
            rec = self.store.load_source(name) or {}
            status = freshness(rec.get("updated_at"), c.interval, now)
            out[name] = {
                "status": status,
                "interval": c.interval,
                "updated_at": rec.get("updated_at"),
                "last_attempt": rec.get("last_attempt"),
                "error": rec.get("last_error"),
                "fail_count": rec.get("fail_count", 0),
                "data": rec.get("payload"),  # last known values; UI marks them by status
            }
        return out
