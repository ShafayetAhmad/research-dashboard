import asyncio, json, sys, tempfile, unittest
from pathlib import Path
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from dashboard.notify import Notifier, NotifyError  # noqa: E402

TOPIC = "dash-" + "a" * 28


def make(tmp, handler, topic=TOPIC):
    if topic is not None:
        (Path(tmp) / "ntfy_topic").write_text(topic + "\n")
    return Notifier(Path(tmp), client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


class Notify(unittest.TestCase):
    def test_sends_json_with_click_link(self):
        seen = []
        def h(req):
            seen.append((str(req.url), json.loads(req.content))); return httpx.Response(200, json={})
        with tempfile.TemporaryDirectory() as t:
            n = make(t, h)
            asyncio.run(n.send("A <b>paper</b>", "https://arxiv.org/abs/1?utm_source=x"))
        url, body = seen[0]
        self.assertEqual(url, "https://ntfy.sh")
        self.assertEqual(body["click"], "https://arxiv.org/abs/1")
        self.assertEqual(body["topic"], TOPIC)
        self.assertNotIn("<", body["title"])

    def test_not_set_up(self):
        with tempfile.TemporaryDirectory() as t:
            n = make(t, lambda r: httpx.Response(200), topic=None)
            self.assertFalse(n.configured())
            with self.assertRaises(NotifyError):
                asyncio.run(n.send("x", "https://example.com/"))

    def test_bad_topic_and_bad_url_refused(self):
        with tempfile.TemporaryDirectory() as t:
            n = make(t, lambda r: httpx.Response(200), topic="short")
            self.assertFalse(n.configured())
        with tempfile.TemporaryDirectory() as t:
            n = make(t, lambda r: httpx.Response(200))
            for u in ("javascript:alert(1)", "file:///etc/passwd", "ftp://x/y"):
                with self.assertRaises(NotifyError):
                    asyncio.run(n.send("x", u))

    def test_errors_never_contain_topic(self):
        def boom(req): raise httpx.ConnectError("failed " + str(req.url))
        with tempfile.TemporaryDirectory() as t:
            n = make(t, boom)
            with self.assertRaises(NotifyError) as c:
                asyncio.run(n.send("x", "https://example.com/"))
            self.assertNotIn(TOPIC, str(c.exception))
            n2 = make(t, lambda r: httpx.Response(500))
            with self.assertRaises(NotifyError) as c2:
                asyncio.run(n2.send("x", "https://example.com/"))
            self.assertIn("500", str(c2.exception)); self.assertNotIn(TOPIC, str(c2.exception))

    def test_hourly_limit(self):
        with tempfile.TemporaryDirectory() as t:
            n = make(t, lambda r: httpx.Response(200))
            async def go():
                for _ in range(30): await n.send("x", "https://example.com/")
                with self.assertRaises(NotifyError): await n.send("x", "https://example.com/")
            asyncio.run(go())

    def test_server_must_be_https(self):
        with self.assertRaises(ValueError):
            Notifier(Path("/tmp"), "http://ntfy.sh")


if __name__ == "__main__":
    unittest.main()
