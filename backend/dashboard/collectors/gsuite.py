"""Google Calendar, Gmail and Tasks, read-only. Parsers are pure functions so they can be tested without Google.

Privacy: the payload carries titles, senders and subjects (the page hides them until tapped). It never carries message
bodies, snippets, attendee lists, notes or attachment names, because those fields are never requested.
All text from Google is untrusted: it is cleaned and length-limited before it is stored.
"""
from __future__ import annotations

from datetime import date, datetime, time as dtime, timedelta, timezone
from email.header import decode_header, make_header
from email.utils import parseaddr
from zoneinfo import ZoneInfo

from ..config import section_hash
from ..google import GoogleApi, GoogleAuth
from ..httpclient import FetchError
from ..textutil import clean_text

CAL = "https://www.googleapis.com/calendar/v3"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
TASKS = "https://www.googleapis.com/tasks/v1"
MAX_CALENDARS = 8
MAX_EVENTS = 60
MAX_TASKS = 30
UPCOMING_DAYS = 7

_APIS: dict[str, GoogleApi] = {}


def api_for(cfg) -> GoogleApi:
    """One shared client per state directory. Credential files are read when needed, so installing them later works."""
    key = str(cfg.state_dir)
    if key not in _APIS:
        _APIS[key] = GoogleApi(GoogleAuth(cfg.state_dir / "google_client.json", cfg.state_dir / "google_token.json"))
    return _APIS[key]


async def close_all() -> None:
    apis = list(_APIS.values())
    _APIS.clear()
    for a in apis:
        await a.aclose()


# ---------------------------------------------------------------- calendar

def _when(node: object, tz: ZoneInfo, end: bool = False) -> tuple[float, bool] | None:
    """(epoch seconds, all_day) from a Calendar start/end node. All-day dates are local midnight; end dates are exclusive."""
    if not isinstance(node, dict):
        return None
    try:
        if isinstance(node.get("dateTime"), str):
            dt = datetime.fromisoformat(node["dateTime"])
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=tz)
            return dt.timestamp(), False
        if isinstance(node.get("date"), str):
            d = date.fromisoformat(node["date"])
            return datetime.combine(d, dtime.min, tzinfo=tz).timestamp(), True
    except ValueError:
        return None
    return None


def parse_events(raw: dict, tz: ZoneInfo, deadline: bool, calendar_label: str) -> list[dict]:
    out = []
    items = raw.get("items")
    if not isinstance(items, list):
        raise FetchError("calendar response has no items list")
    for ev in items[:200]:
        if not isinstance(ev, dict) or ev.get("status") == "cancelled":
            continue
        s, e = _when(ev.get("start"), tz), _when(ev.get("end"), tz)
        if s is None:
            continue
        title = clean_text(ev.get("summary") or "", 120) or "(no title)"
        out.append({"title": title, "start": s[0], "end": (e[0] if e else s[0]), "all_day": s[1],
                    "place": clean_text(ev.get("location") or "", 80) or None,
                    "deadline": deadline, "calendar": clean_text(calendar_label, 40)})
    return out


def split_days(events: list[dict], tz: ZoneInfo, now: float) -> dict:
    """Today = overlaps today's local day (so a multi-day all-day event shows today). Upcoming = starts later, within the window."""
    today = datetime.fromtimestamp(now, tz).date()
    t0 = datetime.combine(today, dtime.min, tzinfo=tz).timestamp()
    t1 = datetime.combine(today + timedelta(days=1), dtime.min, tzinfo=tz).timestamp()
    ordered = sorted(events, key=lambda e: (e["start"], e["title"]))
    todays = [e for e in ordered if e["start"] < t1 and e["end"] > t0 and not (e["end"] <= now and not e["all_day"])]
    upcoming = [e for e in ordered if e["start"] >= t1]
    return {"today": todays[:20], "upcoming": upcoming[:30]}


def pick_calendars(raw: dict) -> list[dict]:
    items = raw.get("items")
    if not isinstance(items, list):
        raise FetchError("calendar list has no items")
    chosen = []
    for c in items:
        if not isinstance(c, dict) or not isinstance(c.get("id"), str):
            continue
        if c.get("accessRole") == "freeBusyReader" or c.get("selected") is False or c.get("hidden"):
            continue
        name = str(c.get("summaryOverride") or c.get("summary") or "")
        chosen.append({"id": c["id"], "name": name, "deadline": name.strip().lower() == "deadlines"})
    chosen.sort(key=lambda c: (not c["deadline"], c["name"]))
    return chosen[:MAX_CALENDARS]


class CalendarCollector:
    name = "calendar"
    interval = 300.0
    timeout = 60.0

    def __init__(self, cfg, api: GoogleApi):
        self.api, self.tz = api, ZoneInfo(cfg.timezone)
        self.config_hash = section_hash(cfg, "google")

    async def fetch(self) -> dict:
        now = datetime.now(self.tz)
        start = datetime.combine(now.date(), dtime.min, tzinfo=self.tz)
        end = start + timedelta(days=UPCOMING_DAYS + 1)
        cals = pick_calendars(await self.api.get_json(f"{CAL}/users/me/calendarList",
                                                      {"maxResults": 50, "fields": "items(id,summary,summaryOverride,selected,hidden,accessRole)"}))
        events, failed = [], 0
        for c in cals:
            try:
                raw = await self.api.get_json(f"{CAL}/calendars/{_quote(c['id'])}/events", {
                    "timeMin": start.isoformat(), "timeMax": end.isoformat(), "singleEvents": "true", "orderBy": "startTime",
                    "maxResults": MAX_EVENTS, "fields": "items(summary,location,start,end,status)"})
                events.extend(parse_events(raw, self.tz, c["deadline"], c["name"]))
            except FetchError as exc:
                failed += 1
                if str(exc).startswith("Google"):
                    raise
        if cals and failed == len(cals):
            raise FetchError("no calendar could be read")
        out = split_days(events, self.tz, now.timestamp())
        out["calendars"] = len(cals)
        out["calendars_failed"] = failed
        return out


def _quote(s: str) -> str:
    from urllib.parse import quote
    return quote(s, safe="")


# ---------------------------------------------------------------- gmail

def decode_header_text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    try:
        value = str(make_header(decode_header(value)))
    except Exception:  # noqa: BLE001 - a malformed encoded word must not break the card
        pass
    return clean_text(value, limit)


def parse_message(raw: dict) -> dict | None:
    if not isinstance(raw, dict):
        return None
    headers = {}
    for h in (raw.get("payload") or {}).get("headers") or []:
        if isinstance(h, dict) and isinstance(h.get("name"), str):
            headers[h["name"].lower()] = h.get("value")
    name, addr = parseaddr(decode_header_text(headers.get("from"), 200))
    sender = clean_text(name or addr, 60) or "(unknown sender)"
    try:
        ts = int(raw["internalDate"]) / 1000.0
    except (KeyError, ValueError, TypeError):
        ts = None
    return {"from": sender, "subject": decode_header_text(headers.get("subject"), 120) or "(no subject)", "ts": ts}


class GmailCollector:
    name = "gmail"
    interval = 600.0
    timeout = 60.0

    def __init__(self, cfg, api: GoogleApi):
        self.api = api
        self.config_hash = section_hash(cfg, "google")

    async def fetch(self) -> dict:
        label = await self.api.get_json(f"{GMAIL}/labels/INBOX", {"fields": "messagesUnread"})
        unread = label.get("messagesUnread")
        if isinstance(unread, bool) or not isinstance(unread, int) or unread < 0:
            raise FetchError("gmail unread count missing")
        lst = await self.api.get_json(f"{GMAIL}/messages", {"q": "is:unread is:important in:inbox", "maxResults": 5, "fields": "messages(id)"})
        ids = [m["id"] for m in (lst.get("messages") or []) if isinstance(m, dict) and isinstance(m.get("id"), str)][:5]
        items = []
        for mid in ids:
            raw = await self.api.get_json(f"{GMAIL}/messages/{_quote(mid)}", {
                "format": "metadata", "metadataHeaders": ["From", "Subject"], "fields": "internalDate,payload/headers"})
            m = parse_message(raw)
            if m:
                items.append(m)
        return {"unread": unread, "important": items}


# ---------------------------------------------------------------- tasks

def parse_tasks(raw: dict, list_name: str) -> list[dict]:
    items = raw.get("items")
    if items is None:
        return []
    if not isinstance(items, list):
        raise FetchError("tasks response malformed")
    out = []
    for t in items[:200]:
        if not isinstance(t, dict) or t.get("status") == "completed" or t.get("deleted"):
            continue
        title = clean_text(t.get("title") or "", 120)
        if not title:
            continue
        due = None
        if isinstance(t.get("due"), str):
            try:
                due = date.fromisoformat(t["due"][:10]).isoformat()   # Tasks stores a date; the time part is meaningless
            except ValueError:
                due = None
        out.append({"title": title, "due": due, "list": clean_text(list_name, 40)})
    return out


class TasksCollector:
    name = "gtasks"
    interval = 300.0
    timeout = 60.0

    def __init__(self, cfg, api: GoogleApi):
        self.api, self.tz = api, ZoneInfo(cfg.timezone)
        self.config_hash = section_hash(cfg, "google")

    async def fetch(self) -> dict:
        lists = await self.api.get_json(f"{TASKS}/users/@me/lists", {"maxResults": 20, "fields": "items(id,title)"})
        tasks = []
        for tl in [x for x in (lists.get("items") or []) if isinstance(x, dict) and isinstance(x.get("id"), str)][:5]:
            raw = await self.api.get_json(f"{TASKS}/lists/{_quote(tl['id'])}/tasks", {
                "showCompleted": "false", "showHidden": "false", "maxResults": 100, "fields": "items(title,due,status)"})
            tasks.extend(parse_tasks(raw, str(tl.get("title") or "")))
        tasks.sort(key=lambda t: (t["due"] is None, t["due"] or "", t["title"]))
        today = datetime.now(self.tz).date().isoformat()
        return {"tasks": tasks[:MAX_TASKS], "total": len(tasks),
                "overdue": sum(1 for t in tasks if t["due"] and t["due"] < today),
                "due_today": sum(1 for t in tasks if t["due"] == today)}
