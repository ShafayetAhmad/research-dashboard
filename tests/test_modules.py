import json
import sys
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from fastapi.testclient import TestClient  # noqa: E402

from dashboard.app import create_app  # noqa: E402
from dashboard.bibtex import to_bibtex  # noqa: E402
from dashboard.collectors.aitech import parse_hn_item, pick_recent  # noqa: E402
from dashboard.collectors.news import build_categories  # noqa: E402
from dashboard.collectors.opportunities import shape  # noqa: E402
from dashboard.collectors.research import parse_arxiv, parse_crossref, parse_hf_daily, parse_openalex  # noqa: E402
from dashboard.collectors.weather import parse_weather  # noqa: E402
from dashboard.config import Config, load_config  # noqa: E402
from dashboard.feeds import parse_feed  # noqa: E402
from dashboard.httpclient import FetchError  # noqa: E402
from dashboard.prayer import Params, times_for  # noqa: E402
from dashboard.ranking import Topics, dedupe, score_item  # noqa: E402
from dashboard.textutil import clean_text, parse_timestamp, safe_url  # noqa: E402

NOW = 1_800_000_000.0  # fixed clock for date logic
# Reference location for the prayer-time cross-check; tests/data/prayer_reference.json was computed for it.
REF_PLACE = Params(lat=51.5074, lon=-0.1278, tz="Europe/London")


class TextSanitising(unittest.TestCase):
    def test_tags_scripts_and_entities_removed(self):
        raw = '<a href="https://x.example/">Hello</a> <script>alert(1)</script><img src=x onerror=alert(1)>&lt;b&gt;bold&lt;/b&gt;'
        out = clean_text(raw)
        for bad in ("<", "script", "onerror", "alert", "href"):
            self.assertNotIn(bad, out.replace("‹", "").replace("›", "")) if bad in ("<",) else self.assertNotIn(bad, out)
        self.assertIn("Hello", out)

    def test_double_encoded_markup_does_not_come_back(self):
        out = clean_text("&amp;lt;script&amp;gt;alert(1)&amp;lt;/script&amp;gt;")
        self.assertNotIn("<", out)

    def test_control_and_bidi_characters_dropped(self):
        self.assertEqual(clean_text("a‮b\x00c​d"), "abcd")

    def test_length_limit(self):
        self.assertLessEqual(len(clean_text("x" * 5000, 100)), 100)

    def test_safe_url(self):
        self.assertIsNone(safe_url("javascript:alert(1)"))
        self.assertIsNone(safe_url("data:text/html,hi"))
        self.assertIsNone(safe_url("//evil.example/x"))
        self.assertIsNone(safe_url("https://user:pw@evil.example/"))
        self.assertIsNone(safe_url("https://a.example/ with space"))
        self.assertIsNone(safe_url("https://a.example/" + "a" * 3000))
        self.assertEqual(safe_url("https://A.example/p?utm_source=x&id=1#frag"), "https://a.example/p?id=1")

    def test_timestamps(self):
        self.assertIsNone(parse_timestamp("2030-01-01", NOW))                       # far future: unknown
        self.assertIsNone(parse_timestamp("1970-01-02", NOW))
        self.assertIsNotNone(parse_timestamp("Tue, 01 Dec 26 00:00:00 +0600", 1_797_000_000.0))
        self.assertIsNotNone(parse_timestamp("2026-11-30\nT03:30:00\nZ", 1_797_000_000.0))   # Science feed format
        self.assertIsNone(parse_timestamp("Tue, 01 Dec 26 00:00:00 +0600", 1_795_000_000.0))   # >1 day in the future
        self.assertIsNone(parse_timestamp("not a date", NOW))


class FeedParsing(unittest.TestCase):
    RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
      <item><title>&lt;a href="https://x.example/a"&gt;Headline one&lt;/a&gt;</title><link>https://x.example/a?utm_source=z</link>
        <pubDate>Mon, 15 Jan 2027 10:00:00 +0000</pubDate><description>&lt;p&gt;Body &lt;script&gt;x()&lt;/script&gt;&lt;/p&gt;</description></item>
      <item><title>Bad link</title><link>javascript:alert(1)</link></item>
      <item><title>Undated</title><link>https://x.example/u</link></item>
    </channel></rss>"""

    def test_html_in_title_is_stripped_and_bad_links_dropped(self):
        items = parse_feed(self.RSS, "T", now=1_800_000_000.0 - 86400 * 30)
        titles = [i["title"] for i in items]
        self.assertIn("Headline one", titles)                # some real feeds put an <a> tag in <title>
        self.assertNotIn("Bad link", titles)
        self.assertEqual(next(i for i in items if i["title"] == "Headline one")["url"], "https://x.example/a")
        self.assertNotIn("script", " ".join(i["summary"] for i in items))

    def test_html_page_is_rejected(self):
        with self.assertRaises(FetchError):
            parse_feed(b"<html><body>Not a feed", "T")


class NewsAndAiTech(unittest.TestCase):
    def test_recent_only_deduped_and_capped(self):
        mk = lambda t, ts, src="S", url=None: {"id": t, "title": t, "url": url or f"https://x/{t}", "source": src, "ts": ts, "summary": ""}  # noqa: E731
        fetched = {"world": [mk("Same headline here", NOW - 60, "A"), mk("Same headline here!", NOW - 120, "B", "https://y/1"),
                          mk("Old", NOW - 86400 * 5), mk("Undated", None)] + [mk(f"Item number {i} ok", NOW - 3600 - 100 * i) for i in range(10)]}
        cats = build_categories({"per_category": 5, "max_age_hours": 48, "category": [{"id": "world", "label": "World"}]}, fetched, NOW)
        titles = [i["title"] for i in cats[0]["items"]]
        self.assertEqual(len(titles), 5)
        self.assertNotIn("Old", titles)
        self.assertNotIn("Undated", titles)
        self.assertEqual(sum(t.startswith("Same headline") for t in titles), 1)   # duplicate merged, one kept

    def test_pick_recent_limits_per_source(self):
        items = [{"id": str(i), "title": f"T{i}", "url": "https://x/", "source": "Big", "ts": NOW - i, "summary": ""} for i in range(20)]
        self.assertEqual(len(pick_recent(items, NOW, 10, per_source=4)), 4)

    def test_hn_item_validation(self):
        good = {"id": 1, "type": "story", "score": 300, "time": int(NOW), "title": "Hi <b>there</b>", "url": "javascript:alert(1)", "descendants": 5}
        r = parse_hn_item(good, 150)
        self.assertEqual(r["title"], "Hi there")
        self.assertTrue(r["url"].startswith("https://news.ycombinator.com/"))       # bad URL replaced by the discussion link
        self.assertIsNone(parse_hn_item({**good, "score": 10}, 150))
        self.assertIsNone(parse_hn_item({**good, "type": "comment"}, 150))
        self.assertIsNone(parse_hn_item({**good, "score": "999"}, 150))
        self.assertIsNone(parse_hn_item({**good, "dead": True}, 150))


class WeatherParsing(unittest.TestCase):
    GOOD = {"current": {"time": "2026-12-01T01:45", "temperature_2m": 10.5, "weather_code": 61, "wind_speed_10m": 5, "is_day": 0},
            "daily": {"time": ["2026-12-01"], "weather_code": [3], "temperature_2m_max": [12], "temperature_2m_min": [8],
                      "sunrise": ["2026-12-01T07:43"], "sunset": ["2026-12-01T15:54"]}}

    def test_ok(self):
        w = parse_weather(self.GOOD, "Springfield")
        self.assertEqual((w["temp"], w["summary"], w["days"][0]["sunset"]), (10.5, "Light rain", "2026-12-01T15:54"))
        self.assertEqual((w["days"][0]["max"], w["units"]), (12, {"temperature": "°C", "wind": "km/h"}))

    def test_fahrenheit_and_mph(self):
        hot = json.loads(json.dumps(self.GOOD))
        hot["current"]["temperature_2m"] = 104          # 40 °C: valid in Fahrenheit, would be rejected as Celsius
        w = parse_weather(hot, "Springfield", "fahrenheit", "mph")
        self.assertEqual((w["temp"], w["units"]), (104, {"temperature": "°F", "wind": "mph"}))
        with self.assertRaises(FetchError):
            parse_weather(hot, "Springfield", "celsius", "kmh")

    def test_absurd_value_is_rejected_not_shown(self):
        bad = json.loads(json.dumps(self.GOOD))
        bad["current"]["temperature_2m"] = 999
        with self.assertRaises(FetchError):
            parse_weather(bad, "Springfield")

    def test_missing_sections_rejected(self):
        with self.assertRaises(FetchError):
            parse_weather({}, "Springfield")


class ResearchParsing(unittest.TestCase):
    def test_arxiv(self):
        body = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/2601.01234v1</id>
          <title>Flood &lt;script&gt;x&lt;/script&gt; model</title><summary>Abstract text</summary><published>2026-11-28T10:00:00Z</published>
          <author><name>A. Author</name></author></entry>
          <entry><id>http://evil.example/abs/1</id><title>Not arxiv</title></entry></feed>"""
        items = parse_arxiv(body, 1_795_000_000.0)
        self.assertEqual(len(items), 1)
        self.assertEqual((items[0]["arxiv_id"], items[0]["url"]), ("2601.01234", "https://arxiv.org/abs/2601.01234"))
        self.assertNotIn("script", items[0]["title"])

    def test_openalex_abstract_and_doi(self):
        raw = {"results": [{"title": "T", "doi": "https://doi.org/10.1000/ABC", "publication_date": "2026-11-20",
                            "abstract_inverted_index": {"world": [1], "Hello": [0]}, "authorships": [{"author": {"display_name": "X Y"}}],
                            "primary_location": {"source": {"display_name": "J"}}}]}
        it = parse_openalex(raw, 1_795_000_000.0)[0]
        self.assertEqual((it["doi"], it["abstract"], it["url"]), ("10.1000/abc", "Hello world", "https://doi.org/10.1000/abc"))

    def test_openalex_hostile_index_cannot_blow_up(self):
        raw = {"results": [{"title": "T", "doi": "not a doi", "landing": "x", "primary_location": {"landing_page_url": "https://x.example/p"},
                            "abstract_inverted_index": {"a": [10**9], "b": "oops"}}]}
        it = parse_openalex(raw, 1_795_000_000.0)[0]
        self.assertEqual(it["abstract"], "")
        self.assertIsNone(it["doi"])

    def test_crossref_strips_jats(self):
        raw = {"message": {"items": [{"DOI": "10.1016/j.x.1", "title": ["Flood <i>tests</i>"], "abstract": "<jats:p>Abstract <jats:italic>here</jats:italic></jats:p>",
                                      "author": [{"given": "A", "family": "B"}], "created": {"date-time": "2026-11-30T09:00:00Z"}}]}}
        it = parse_crossref(raw, {"name": "Example Journal", "prior": 60}, 1_795_000_000.0)[0]
        self.assertEqual((it["title"], it["abstract"], it["prior"]), ("Flood tests", "Abstract here", 60))

    def test_hf_requires_valid_arxiv_id(self):
        raw = [{"paper": {"id": "2601.00001", "title": "Good", "summary": "s"}}, {"paper": {"id": "../../etc/passwd", "title": "Bad"}}, "junk"]
        self.assertEqual([i["arxiv_id"] for i in parse_hf_daily(raw, 1_795_000_000.0)], ["2601.00001"])


# Ranking fixture: independent of the example config so editing config/topics.toml never breaks the tests.
TOPICS = {
    "tier_weights": {"t1": 100, "t2": 50, "t3": 25},
    "ai_signal": {"keywords": ["machine learning", "deep learning", "neural", "ai", "reinforcement learning", "surrogate"]},
    "topic": [
        {"name": "AI x climate", "tier": 1, "needs_ai": True, "keywords": ["climate", "flood", "weather forecasting"]},
        {"name": "CFD", "tier": 1, "needs_ai": True, "needs_context": ["atmosphere", "ocean", "climate"],
         "keywords": ["computational fluid dynamics", "cfd", "turbulence"]},
        {"name": "LLM / RAG / agents", "tier": 2, "keywords": ["llm", "rag", "ai agent", "large language model"]},
        {"name": "BIM", "tier": 3, "keywords": ["bim"]},
    ],
}


class Ranking(unittest.TestCase):
    def setUp(self):
        self.t = Topics(TOPICS)

    def tier(self, text):
        return self.t.match(text)[0]

    def test_ai_times_domain_is_tier1(self):
        self.assertEqual(self.tier("Reinforcement learning for flood early warning"), 1)

    def test_domain_without_ai_is_demoted(self):
        self.assertEqual(self.tier("Community flood preparedness education"), 2)

    def test_cfd_needs_context_for_tier1(self):
        self.assertEqual(self.tier("Neural surrogates for aircraft wing CFD"), 2)
        self.assertEqual(self.tier("Deep learning CFD surrogate for ocean turbulence"), 1)

    def test_example_config_topics_load(self):
        t = Topics(load_config(Path(__file__).resolve().parents[1] / "config" / "dashboard.toml").topics)
        self.assertTrue(t.topics)
        self.assertTrue(all(isinstance(q, str) and q for _, q in t.arxiv_queries()))

    def test_short_keywords_need_word_boundaries(self):
        self.assertIsNone(self.tier("Brain imaging of the cerebral cortex"))   # contains 'rag'/'bim'-like substrings only

    def test_score_orders_tier_then_recency(self):
        a = score_item({"title": "LLM agents for code", "abstract": "", "ts": NOW - 86400}, self.t, NOW)
        b = score_item({"title": "AI flood model with deep learning", "abstract": "", "ts": NOW - 86400 * 20}, self.t, NOW)
        self.assertGreater(b["score"], a["score"])

    def test_dedupe_merges_doi_and_title(self):
        a = {"title": "A long title about coastal flood modelling", "source": "arXiv", "arxiv_id": "2601.1", "abstract": "short"}
        b = {"title": "A long title about Coastal Flood Modelling!", "source": "OpenAlex", "doi": "10.1/x", "abstract": "a longer abstract"}
        out = dedupe([a, b, {"title": "Other paper entirely different", "source": "X"}])
        self.assertEqual(len(out), 2)
        self.assertEqual((out[0]["also"], out[0]["doi"], out[0]["abstract"]), (["OpenAlex"], "10.1/x", "a longer abstract"))


class OpportunitiesAndBib(unittest.TestCase):
    def test_no_deadline_is_ever_invented(self):
        item = {"id": "1", "title": "T", "url": "https://x/", "source": "WikiCFP", "ts": None,
                "summary": "2027 Conf on Floods [Xiangtan, China] [Jan 15, 2027 - Jan 17, 2027]"}
        o = shape(item, "cfp")
        self.assertIsNone(o["deadline"])
        self.assertEqual((o["event_dates"], o["location"]), ("Jan 15, 2027 - Jan 17, 2027", "Xiangtan, China"))

    def test_eligibility_is_quoted_not_inferred(self):
        o = shape({"id": "1", "title": "T", "url": "https://x/", "source": "Funder", "ts": 1.0,
                   "summary": "Apply for funding. You must be based at an eligible research organisation. More."}, "funding")
        self.assertEqual(o["eligibility"], "You must be based at an eligible research organisation.")

    def test_bibtex_escapes(self):
        bib = to_bibtex([{"id": "abc", "title": "R&D {x} 50% $y$ \\cmd", "authors": ["A B", "et al."], "doi": "10.1/x", "venue": "Some_J",
                          "ts": 1_700_000_000, "url": "https://doi.org/10.1/x"}])
        self.assertIn(r"R\&D x 50\% \$y\$ cmd", bib)
        self.assertIn("author = {A B}", bib)
        self.assertNotIn("et al.", bib)


class PrayerAccuracy(unittest.TestCase):
    """Cross-check against an independent implementation (Aladhan, method 15). Not a mosque timetable."""

    def test_against_reference(self):
        ref = json.loads((Path(__file__).parent / "data" / "prayer_reference.json").read_text())["days"]
        self.assertGreater(len(ref), 20)
        worst = {}
        for day, times in ref.items():
            y, m, d = map(int, day.split("-"))
            ours = times_for(date(y, m, d), REF_PLACE)
            for k, hhmm in times.items():
                h, mi = map(int, hhmm.split(":"))
                err = abs(ours[k].hour * 60 + ours[k].minute + ours[k].second / 60 - (h * 60 + mi))
                worst[k] = max(worst.get(k, 0), err)
        limits = {"fajr": 2.0, "sunrise": 1.0, "dhuhr": 2.0, "asr": 3.0, "maghrib": 1.0, "isha": 2.0}
        for k, lim in limits.items():
            self.assertLessEqual(worst[k], lim, f"{k} differs by {worst[k]:.2f} min")

    def test_clock_change_days_use_correct_offset(self):
        # UK clocks go forward on 29 Mar 2026 and back on 25 Oct 2026; dhuhr stays near 12:00-13:10 local either side.
        for d in (date(2026, 3, 28), date(2026, 3, 29), date(2026, 10, 24), date(2026, 10, 25)):
            t = times_for(d, REF_PLACE)["dhuhr"]
            self.assertTrue(11 <= t.hour <= 13, f"{d}: {t}")
        self.assertEqual(times_for(date(2026, 3, 29), REF_PLACE)["dhuhr"].utcoffset().total_seconds(), 3600)
        self.assertEqual(times_for(date(2026, 10, 25), REF_PLACE)["dhuhr"].utcoffset().total_seconds(), 0)


class ApiPapersAndTasks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cfg = Config(state_dir=Path(self.tmp.name), frontend_dir=Path(self.tmp.name) / "none", enabled_modules=("host",))
        self.app = create_app(cfg)
        self.c = TestClient(self.app, base_url="http://127.0.0.1:8750")
        self.c.__enter__()
        tok = self.c.get("/api/session").json()["csrf"]
        self.h = {"Origin": "http://127.0.0.1:8750", "X-CSRF-Token": tok}

    def tearDown(self):
        self.c.__exit__(None, None, None)
        self.tmp.cleanup()

    def test_cannot_save_a_paper_the_server_does_not_know(self):
        r = self.c.post("/api/papers", json={"id": "x", "action": "save", "title": "<script>"}, headers=self.h)
        self.assertEqual(r.status_code, 404)

    def test_save_uses_server_data_and_exports_bibtex(self):
        self.app.state.store.save_success("research", {"items": [{"id": "p1", "title": "Real title", "url": "https://x/", "authors": ["A"], "ts": 1_700_000_000.0}]})
        # the scheduler only knows registered collectors, so register a stand-in that reads the stored row
        class R:
            name, interval = "research", 3600.0
        self.app.state.scheduler.register(R())
        r = self.c.post("/api/papers", json={"id": "p1", "action": "save", "title": "client lies"}, headers=self.h)
        self.assertEqual(r.json()["saved_ids"], ["p1"])
        bib = self.c.get("/api/saved.bib")
        self.assertIn("Real title", bib.text)
        self.assertNotIn("client lies", bib.text)
        self.assertIn("attachment", bib.headers["content-disposition"])
        self.assertEqual(self.c.post("/api/papers", json={"id": "p1", "action": "unsave"}, headers=self.h).json()["saved_ids"], [])

    def test_touchtest_stores_only_validated_results(self):
        ok = {"diagnosis": "ok", "width": 1080, "height": 1920, "taps": [{"target": "tl", "x": 130, "y": 230}]}
        self.assertEqual(self.c.post("/api/touchtest", json=ok, headers=self.h).status_code, 200)
        self.assertEqual(self.c.get("/api/touchtest").json()["diagnosis"], "ok")
        for bad in ({**ok, "diagnosis": "rm -rf /"}, {**ok, "width": 5}, {**ok, "taps": [{"target": "zz", "x": 1, "y": 1}]},
                    {**ok, "taps": [{"target": "tl", "x": 10**9, "y": 1}]}):
            self.assertEqual(self.c.post("/api/touchtest", json=bad, headers=self.h).status_code, 422)
        self.assertEqual(self.c.post("/api/touchtest", json=ok).status_code, 403)

    def test_tasks_roundtrip_and_sanitising(self):
        r = self.c.post("/api/tasks", json={"action": "add", "text": "  Write <b>intro</b>  "}, headers=self.h)
        t = r.json()["tasks"][0]
        self.assertEqual(t["text"], "Write intro")
        self.assertEqual(self.c.post("/api/tasks", json={"action": "toggle", "id": t["id"]}, headers=self.h).json()["tasks"][0]["done"], 1)
        self.assertEqual(self.c.post("/api/tasks", json={"action": "delete", "id": t["id"]}, headers=self.h).json()["tasks"], [])
        self.assertEqual(self.c.post("/api/tasks", json={"action": "add", "text": "  "}, headers=self.h).status_code, 422)
        self.assertEqual(self.c.post("/api/tasks", json={"action": "add", "text": "x"}).status_code, 403)   # no CSRF


if __name__ == "__main__":
    unittest.main()
