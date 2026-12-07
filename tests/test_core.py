import asyncio
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from fastapi.testclient import TestClient  # noqa: E402

from dashboard.app import create_app  # noqa: E402
from dashboard.collectors.host import HostCollector, parse_cpu_times, parse_meminfo  # noqa: E402
from dashboard.config import Config, load_config  # noqa: E402
from dashboard.scheduler import STARTUP_RETRY_CAP, Scheduler, backoff_delay, freshness, safe_error  # noqa: E402
from dashboard.store import Store  # noqa: E402


class Flaky:
    name = "flaky"
    interval = 60.0

    def __init__(self):
        self.fail = True

    async def fetch(self):
        if self.fail:
            raise RuntimeError("boom https://secret.example/?token=abc")
        return {"value": 1}


class DescribeErrorTests(unittest.TestCase):
    def test_chain_and_errno_but_never_message_text(self):
        import socket
        import httpx
        from dashboard.httpclient import describe
        try:
            try:
                raise socket.gaierror(-2, "Name or service not known for https://x.example/?token=abc")
            except socket.gaierror as inner:
                raise httpx.ConnectError("all connection attempts failed https://x.example/?token=abc") from inner
        except httpx.ConnectError as exc:
            text = describe(exc)
        self.assertEqual(text, "ConnectError <- gaierror(-2)")
        self.assertNotIn("token", text)
        self.assertEqual(describe(ConnectionRefusedError(111, "x")), "ConnectionRefusedError(ECONNREFUSED)")
        self.assertEqual(describe(RuntimeError("secret")), "RuntimeError")


class FreshnessAndBackoff(unittest.TestCase):
    def test_freshness_bands(self):
        now = 10_000.0
        self.assertEqual(freshness(None, 60, now), "unavailable")
        self.assertEqual(freshness(now - 100, 60, now), "fresh")
        self.assertEqual(freshness(now - 121, 60, now), "stale")
        self.assertEqual(freshness(now - 361, 60, now), "unavailable")

    def test_backoff_doubles_and_caps(self):
        mid = lambda: 0.5  # noqa: E731 - jitter factor exactly 1.0
        self.assertEqual(backoff_delay(1, mid), 60)
        self.assertEqual(backoff_delay(2, mid), 120)
        self.assertEqual(backoff_delay(3, mid), 240)
        self.assertEqual(backoff_delay(20, mid), 3600)
        self.assertGreaterEqual(backoff_delay(20, lambda: 0.0), 3600 * 0.8)
        self.assertAlmostEqual(backoff_delay(20, lambda: 1.0), 3600 * 1.2)

    def test_backoff_never_exceeds_the_source_interval(self):
        mid = lambda: 0.5  # noqa: E731
        self.assertEqual(backoff_delay(20, mid, interval=1800), 1800)
        self.assertEqual(backoff_delay(1, mid, interval=1800), 60)
        self.assertEqual(backoff_delay(20, mid, interval=15), 60)       # floor: one minute
        self.assertEqual(backoff_delay(20, mid, interval=6 * 3600), 3600)  # hard cap

    def test_error_text_never_contains_url(self):
        self.assertNotIn("secret.example", safe_error(RuntimeError("boom https://secret.example/?token=abc")))


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "t.db")

    async def asyncTearDown(self):
        self.store.close()
        self.tmp.cleanup()

    async def test_failure_then_success_is_recorded_honestly(self):
        c = Flaky()
        s = Scheduler(self.store)
        s.register(c)
        self.assertEqual(s.snapshot()["flaky"]["status"], "unavailable")
        self.assertIsNone(s.snapshot()["flaky"]["data"])  # nothing invented before first success
        self.assertFalse(await s.run_once(c))
        snap = s.snapshot()["flaky"]
        self.assertEqual(snap["fail_count"], 1)
        self.assertNotIn("secret.example", snap["error"])
        c.fail = False
        self.assertTrue(await s.run_once(c))
        snap = s.snapshot()["flaky"]
        self.assertEqual((snap["status"], snap["fail_count"], snap["data"]), ("fresh", 0, {"value": 1}))

    async def test_last_known_data_survives_later_failure(self):
        c = Flaky()
        c.fail = False
        s = Scheduler(self.store)
        s.register(c)
        await s.run_once(c)
        c.fail = True
        await s.run_once(c)
        snap = s.snapshot()["flaky"]
        self.assertEqual(snap["data"], {"value": 1})
        self.assertIsNotNone(snap["error"])
        # and it ages out honestly
        later = time.time() + 7 * c.interval
        self.assertEqual(s.snapshot(later)["flaky"]["status"], "unavailable")

    async def test_persisted_across_restart(self):
        c = Flaky()
        c.fail = False
        s = Scheduler(self.store)
        s.register(c)
        await s.run_once(c)
        s2 = Scheduler(self.store)
        s2.register(c)
        self.assertEqual(s2.snapshot()["flaky"]["data"], {"value": 1})

    async def test_restart_does_not_inherit_a_long_backoff(self):
        c = Flaky()
        s = Scheduler(self.store)
        s.register(c)
        self.store.save_failure("flaky", "FetchError: ConnectError", 25)      # 25 failures: back-off would be an hour
        self.assertLessEqual(s.startup_delay(c), STARTUP_RETRY_CAP)
        self.assertGreater(backoff_delay(25), 1000)                           # the normal back-off is still long
        # a source that is fresh still waits out its interval
        c2 = Flaky()
        c2.name = "ok"
        s.register(c2)
        c2.fail = False
        await s.run_once(c2)
        self.assertGreater(s.startup_delay(c2), c2.interval - 5)
        # a source that never failed and has no data starts at once
        c3 = Flaky()
        c3.name = "new"
        s.register(c3)
        self.assertEqual(s.startup_delay(c3), 0.0)

    async def test_host_collector_reads_real_values(self):
        h = HostCollector()
        first = await h.fetch()
        await asyncio.sleep(0.3)             # CPU counters advance in clock ticks; give them time to move
        second = await h.fetch()
        self.assertIsNone(first["cpu_pct"])  # needs two samples; must not guess
        self.assertGreaterEqual(second["cpu_pct"], 0)
        self.assertGreater(second["mem"]["total_mb"], 1000)
        self.assertGreater(second["uptime_s"], 0)


class ParserTests(unittest.TestCase):
    def test_meminfo(self):
        m = parse_meminfo("MemTotal: 1000 kB\nMemAvailable: 250 kB\nSwapTotal: 100 kB\nSwapFree: 40 kB\n")
        self.assertEqual(m["used_pct"], 75.0)

    def test_cpu(self):
        self.assertEqual(parse_cpu_times("cpu 10 0 10 70 10 0 0 0 0 0\n"), (20, 100))


class ApiSecurity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cfg = Config(state_dir=Path(self.tmp.name), frontend_dir=Path(self.tmp.name) / "none",
                     allowed_hosts=("127.0.0.1:8750", "localhost:8750"))
        self.app = create_app(cfg)
        self.client = TestClient(self.app, base_url="http://127.0.0.1:8750")
        self.client.__enter__()
        self.good = {"Origin": "http://127.0.0.1:8750"}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.tmp.cleanup()

    def test_state_shape_and_headers(self):
        r = self.client.get("/api/state")
        self.assertEqual(r.status_code, 200)
        self.assertIn("host", r.json()["sources"])
        self.assertEqual(r.json()["locale"], {"language": "en-GB", "hour12": False})
        self.assertIn("default-src 'self'", r.headers["content-security-policy"])
        self.assertEqual(r.headers["cache-control"], "no-store")

    def test_health_reports_browser_polling(self):
        self.assertIsNone(self.client.get("/api/health").json()["ui_last_poll_age_s"])
        self.client.get("/api/state", headers={"User-Agent": "curl/8"})                      # not a browser
        self.assertIsNone(self.client.get("/api/health").json()["ui_last_poll_age_s"])
        self.client.get("/api/state", headers={"User-Agent": "Mozilla/5.0 Chrome/156"})
        self.assertLess(self.client.get("/api/health").json()["ui_last_poll_age_s"], 5)

    def test_bad_host_rejected(self):
        r = self.client.get("/api/health", headers={"Host": "evil.example"})
        self.assertEqual(r.status_code, 421)

    def test_post_requires_origin_and_csrf(self):
        body = {"privacy": True}
        self.assertEqual(self.client.post("/api/settings", json=body).status_code, 403)
        self.assertEqual(self.client.post("/api/settings", json=body, headers={"Origin": "http://evil.example"}).status_code, 403)
        self.assertEqual(self.client.post("/api/settings", json=body, headers=self.good).status_code, 403)  # no token
        tok = self.client.get("/api/session").json()["csrf"]
        h = {**self.good, "X-CSRF-Token": tok}
        self.assertEqual(self.client.post("/api/settings", json=body, headers=h).status_code, 200)
        self.assertTrue(self.client.get("/api/state").json()["settings"]["privacy"])

    def test_post_rejects_non_json_and_bad_mode(self):
        tok = self.client.get("/api/session").json()["csrf"]
        h = {**self.good, "X-CSRF-Token": tok}
        self.assertEqual(self.client.post("/api/settings", content="privacy=1",
                                          headers={**h, "Content-Type": "text/plain"}).status_code, 415)
        self.assertEqual(self.client.post("/api/settings", json={"mode": "rm -rf"}, headers=h).status_code, 422)

    def test_no_openapi_or_docs(self):
        for p in ("/docs", "/openapi.json", "/redoc"):
            self.assertEqual(self.client.get(p).status_code, 404)


class ConfigTests(unittest.TestCase):
    def test_refuses_non_loopback(self):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write('[server]\nhost = "0.0.0.0"\n')
        with self.assertRaises(ValueError):
            load_config(f.name)
        Path(f.name).unlink()

    def write(self, text):
        f = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False)
        f.write(text)
        f.close()
        self.addCleanup(Path(f.name).unlink)
        return f.name

    def test_default_config_loads(self):
        cfg = load_config()
        self.assertEqual((cfg.host, cfg.port), ("127.0.0.1", 8750))

    def test_locale_settings(self):
        cfg = load_config(self.write('[locale]\ntimezone = "America/New_York"\nlanguage = "en-US"\nhour12 = true\n'
                                     'temperature_unit = "fahrenheit"\nwind_unit = "mph"\n'))
        self.assertEqual((cfg.timezone, cfg.language, cfg.hour12, cfg.temperature_unit, cfg.wind_unit),
                         ("America/New_York", "en-US", True, "fahrenheit", "mph"))
        cfg = load_config(self.write("[server]\nport = 8750\n"))
        self.assertEqual((cfg.timezone, cfg.language, cfg.hour12, cfg.temperature_unit, cfg.wind_unit),
                         ("UTC", "en-GB", False, "celsius", "kmh"))

    def test_bad_units_are_refused(self):
        for bad in ('temperature_unit = "kelvin"', 'wind_unit = "knots"'):
            with self.assertRaises(ValueError, msg=bad):
                load_config(self.write(f"[locale]\n{bad}\n"))

    def test_weather_and_prayer_need_coordinates(self):
        from dashboard.collectors.prayer import PrayerCollector
        from dashboard.collectors.weather import WeatherCollector
        with self.assertRaises(ValueError):
            WeatherCollector(Config(sources={"weather": {"label": "x"}}), None)
        with self.assertRaises(ValueError):
            PrayerCollector(Config(sources={"prayer": {}}))
        w = WeatherCollector(Config(sources={"weather": {"latitude": 1, "longitude": 2}}, wind_unit="ms"), None)
        self.assertEqual((w.lat, w.lon, w.wind_unit), (1.0, 2.0, "ms"))


if __name__ == "__main__":
    unittest.main()
