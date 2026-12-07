"""Calendar, Gmail and Tasks parsers and collectors, using fake Google responses."""
import asyncio
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from dashboard.collectors.gsuite import (CalendarCollector, GmailCollector, TasksCollector, parse_events,  # noqa: E402
                                         parse_message, parse_tasks, pick_calendars, split_days)
from dashboard.config import Config  # noqa: E402
from dashboard.google import GoogleApi, GoogleAuth  # noqa: E402
from dashboard.httpclient import FetchError  # noqa: E402

LON = ZoneInfo("Europe/London")


def ts(s):
    return datetime.fromisoformat(s).replace(tzinfo=LON).timestamp()


class CalendarParsing(unittest.TestCase):
    def test_timed_and_all_day_and_cancelled(self):
        raw = {"items": [
            {"summary": "Supervision", "location": "QA 101", "start": {"dateTime": "2026-12-07T10:00:00Z"}, "end": {"dateTime": "2026-12-07T11:00:00Z"}},
            {"summary": "Conference", "start": {"date": "2026-12-08"}, "end": {"date": "2026-12-10"}},
            {"summary": "Gone", "status": "cancelled", "start": {"date": "2026-12-08"}, "end": {"date": "2026-12-09"}},
            {"start": {"dateTime": "2026-12-07T12:00:00Z"}, "end": {"dateTime": "2026-12-07T12:30:00Z"}},
            {"summary": "bad", "start": {"dateTime": "not a date"}, "end": {}},
            "junk",
        ]}
        ev = parse_events(raw, LON, False, "Main")
        self.assertEqual([e["title"] for e in ev], ["Supervision", "Conference", "(no title)"])
        self.assertTrue(ev[1]["all_day"])
        self.assertEqual(ev[1]["start"], ts("2026-12-08T00:00:00"))
        self.assertEqual(ev[0]["place"], "QA 101")

    def test_html_in_titles_is_removed(self):
        raw = {"items": [{"summary": "<script>x()</script><b>Viva</b> &amp; talk", "start": {"date": "2026-12-08"}, "end": {"date": "2026-12-09"}}]}
        t = parse_events(raw, LON, False, "Main")[0]["title"]
        self.assertNotIn("<", t)
        self.assertIn("Viva", t)

    def test_all_day_across_the_clock_change_uses_local_midnight(self):
        # 2027-03-28 is the BST start: that local day is 23 h long.
        raw = {"items": [{"summary": "x", "start": {"date": "2027-03-28"}, "end": {"date": "2027-03-29"}}]}
        e = parse_events(raw, LON, False, "Main")[0]
        self.assertEqual(e["end"] - e["start"], 23 * 3600)
        raw = {"items": [{"summary": "x", "start": {"date": "2026-10-25"}, "end": {"date": "2026-10-26"}}]}
        e = parse_events(raw, LON, False, "Main")[0]
        self.assertEqual(e["end"] - e["start"], 25 * 3600)

    def test_split_today_and_upcoming(self):
        now = ts("2026-12-07T09:00:00")
        mk = lambda title, a, b, allday=False: {"title": title, "start": ts(a), "end": ts(b), "all_day": allday, "place": None, "deadline": False, "calendar": "c"}  # noqa: E731
        evs = [mk("done", "2026-12-07T07:00:00", "2026-12-07T08:00:00"),
               mk("now", "2026-12-07T08:30:00", "2026-12-07T09:30:00"),
               mk("later", "2026-12-07T15:00:00", "2026-12-07T16:00:00"),
               mk("multi", "2026-12-06T00:00:00", "2026-12-09T00:00:00", True),
               mk("tomorrow", "2026-12-08T10:00:00", "2026-12-08T11:00:00")]
        out = split_days(evs, LON, now)
        self.assertEqual([e["title"] for e in out["today"]], ["multi", "now", "later"])
        self.assertEqual([e["title"] for e in out["upcoming"]], ["tomorrow"])

    def test_calendar_choice(self):
        raw = {"items": [{"id": "a", "summary": "Main"}, {"id": "b", "summary": "Deadlines"}, {"id": "c", "summary": "x", "selected": False},
                         {"id": "d", "summary": "busy", "accessRole": "freeBusyReader"}, {"id": 5}, {"id": "e", "summary": "h", "hidden": True}]}
        got = pick_calendars(raw)
        self.assertEqual([c["id"] for c in got], ["b", "a"])
        self.assertTrue(got[0]["deadline"])

    def test_missing_items_is_an_error(self):
        with self.assertRaises(FetchError):
            parse_events({}, LON, False, "x")


class GmailParsing(unittest.TestCase):
    def msg(self, frm, subj, internal="1796000000000"):
        return {"internalDate": internal, "payload": {"headers": [{"name": "From", "value": frm}, {"name": "Subject", "value": subj}]}}

    def test_plain_and_encoded(self):
        m = parse_message(self.msg('"Dr Ada Lovelace" <ada@example.org>', "=?UTF-8?B?w4BuZGVybG9wIHJlcG9ydA==?="))
        self.assertEqual(m["from"], "Dr Ada Lovelace")
        self.assertEqual(m["subject"], "Ànderlop report")
        self.assertEqual(m["ts"], 1796000000.0)

    def test_address_only_and_empty(self):
        self.assertEqual(parse_message(self.msg("bob@example.org", ""))["from"], "bob@example.org")
        m = parse_message(self.msg("", "x"))
        self.assertEqual(m["from"], "(unknown sender)")
        self.assertEqual(parse_message({"payload": {}})["subject"], "(no subject)")

    def test_bad_encoding_and_html(self):
        m = parse_message(self.msg("<b>Eve</b> <e@x.org>", "=?UTF-8?B?!!!?= <img src=x onerror=y()>", internal="nope"))
        self.assertNotIn("<", m["from"] + m["subject"])
        self.assertIsNone(m["ts"])

    def test_not_a_dict(self):
        self.assertIsNone(parse_message("x"))


class TaskParsing(unittest.TestCase):
    def test_tasks(self):
        raw = {"items": [{"title": "Write", "due": "2026-12-09T00:00:00.000Z", "status": "needsAction"},
                         {"title": "Done", "status": "completed"}, {"title": "", "status": "needsAction"},
                         {"title": "No due"}, {"title": "Bad due", "due": "soon"}]}
        t = parse_tasks(raw, "My Tasks")
        self.assertEqual([x["title"] for x in t], ["Write", "No due", "Bad due"])
        self.assertEqual(t[0]["due"], "2026-12-09")
        self.assertIsNone(t[2]["due"])

    def test_empty_list_has_no_items_key(self):
        self.assertEqual(parse_tasks({}, "x"), [])

    def test_malformed(self):
        with self.assertRaises(FetchError):
            parse_tasks({"items": "x"}, "x")


def make_api(handler):
    tmp = tempfile.TemporaryDirectory()
    d = Path(tmp.name)
    (d / "c.json").write_text(json.dumps({"installed": {"client_id": "a", "client_secret": "b"}}))
    (d / "t.json").write_text(json.dumps({"refresh_token": "r"}))
    seen = []

    def wrapped(req):
        seen.append(req)
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "AT", "expires_in": 3600})
        return handler(req)
    http = httpx.AsyncClient(transport=httpx.MockTransport(wrapped))
    api = GoogleApi(GoogleAuth(d / "c.json", d / "t.json", client=http), client=http)
    api._tmp = tmp
    return api, seen


class CollectorFlow(unittest.TestCase):
    cfg = Config(timezone="Europe/London")

    def test_calendar_flow_and_request_shape(self):
        def h(req):
            if req.url.path.endswith("/calendarList"):
                return httpx.Response(200, json={"items": [{"id": "me@example.org", "summary": "Main"}, {"id": "dl", "summary": "Deadlines"}]})
            tomorrow = (datetime.now(LON).date()).isoformat()
            return httpx.Response(200, json={"items": [{"summary": "All day", "start": {"date": tomorrow}, "end": {"date": "2999-01-01"}}]})
        api, seen = make_api(h)
        out = asyncio.run(CalendarCollector(self.cfg, api).fetch())
        self.assertEqual(out["calendars"], 2)
        self.assertTrue(any(e["deadline"] for e in out["today"]))
        self.assertTrue(all(r.method == "GET" for r in seen if r.url.host != "oauth2.googleapis.com"))
        ev_reqs = [str(r.url) for r in seen if r.url.path.endswith("/events")]
        self.assertEqual(len(ev_reqs), 2)
        self.assertTrue(any("/calendars/me%40example.org/events" in u for u in ev_reqs))
        self.assertTrue(all("attendees" not in u for u in ev_reqs))

    def test_calendar_all_failing_is_an_error(self):
        def h(req):
            if req.url.path.endswith("/calendarList"):
                return httpx.Response(200, json={"items": [{"id": "a", "summary": "Main"}]})
            return httpx.Response(500)
        api, _ = make_api(h)
        with self.assertRaises(FetchError):
            asyncio.run(CalendarCollector(self.cfg, api).fetch())

    def test_gmail_flow_never_requests_bodies(self):
        def h(req):
            p = req.url.path
            if p.endswith("/labels/INBOX"):
                return httpx.Response(200, json={"messagesUnread": 42})
            if p.endswith("/messages"):
                return httpx.Response(200, json={"messages": [{"id": "m1"}, {"id": "m2"}]})
            return httpx.Response(200, json={"internalDate": "1796000000000", "payload": {"headers": [
                {"name": "From", "value": "A <a@x.org>"}, {"name": "Subject", "value": "Hi"}]}})
        api, seen = make_api(h)
        out = asyncio.run(GmailCollector(self.cfg, api).fetch())
        self.assertEqual(out["unread"], 42)
        self.assertEqual(len(out["important"]), 2)
        for r in seen:
            u = str(r.url)
            self.assertNotIn("format=full", u)
            self.assertNotIn("format=raw", u)
            self.assertNotIn("snippet", u)
        self.assertNotIn("snippet", json.dumps(out))

    def test_gmail_rejects_missing_count(self):
        api, _ = make_api(lambda r: httpx.Response(200, json={}))
        with self.assertRaises(FetchError):
            asyncio.run(GmailCollector(self.cfg, api).fetch())

    def test_tasks_flow(self):
        today = datetime.now(LON).date().isoformat()

        def h(req):
            if req.url.path.endswith("/lists"):
                return httpx.Response(200, json={"items": [{"id": "L1", "title": "My Tasks"}]})
            return httpx.Response(200, json={"items": [{"title": "A", "due": today + "T00:00:00.000Z"}, {"title": "B", "due": "2001-01-01T00:00:00.000Z"}, {"title": "C"}]})
        api, _ = make_api(h)
        out = asyncio.run(TasksCollector(self.cfg, api).fetch())
        self.assertEqual((out["total"], out["overdue"], out["due_today"]), (3, 1, 1))
        self.assertEqual(out["tasks"][-1]["title"], "C")

    def test_not_connected_message_reaches_the_card(self):
        api, _ = make_api(lambda r: httpx.Response(200, json={}))
        for f in (api.auth.client_path, api.auth.token_path):
            f.unlink()
        with self.assertRaises(FetchError) as cm:
            asyncio.run(GmailCollector(self.cfg, api).fetch())
        self.assertEqual(str(cm.exception), "Google not connected")


if __name__ == "__main__":
    unittest.main()
