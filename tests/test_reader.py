import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from dashboard import reader  # noqa: E402

PAGE = """<html><head><title>My &amp; Title</title><style>p{}</style></head><body>
<nav><p>Menu item that is long enough to pass the length filter easily</p></nav>
<article><h1>Headline here</h1>
<p>%s</p><p onclick="x()">Second paragraph <b>with</b> markup <script>alert(1)</script> and enough length to keep.</p>
<ul><li>A list item that is long enough to keep it</li></ul></article>
<footer><p>Footer text that should never be shown to the reader at all</p></footer></body></html>""" % ("Body sentence. " * 30)


class Extract(unittest.TestCase):
    def test_keeps_article_drops_chrome_and_markup(self):
        r = reader.extract(PAGE)
        text = " ".join(b["t"] for b in r["blocks"])
        self.assertEqual(r["title"], "My & Title")
        self.assertIn("Second paragraph with markup", text)
        self.assertNotIn("alert", text)
        self.assertNotIn("Menu item", text)
        self.assertNotIn("Footer text", text)
        self.assertTrue(all(set(b) == {"k", "t"} for b in r["blocks"]))

    def test_no_angle_brackets_survive(self):
        r = reader.extract("<p>" + "&lt;img src=x onerror=1&gt; text " * 5 + "</p>")
        self.assertTrue(all("<" not in b["t"] and ">" not in b["t"] for b in r["blocks"]))

    def test_empty_page(self):
        self.assertEqual(reader.extract("<html><body><div>hi</div></body></html>")["blocks"], [])

    def test_caps(self):
        r = reader.extract("".join("<p>%d %s</p>" % (i, "y" * 1000) for i in range(80)))
        self.assertTrue(r["truncated"])
        self.assertLessEqual(sum(len(b["t"]) for b in r["blocks"]), reader.MAX_CHARS)


class Addresses(unittest.TestCase):
    def test_is_public(self):
        for ip in ("8.8.8.8", "2606:4700:4700::1111"):
            self.assertTrue(reader.is_public(ip), ip)
        for ip in ("127.0.0.1", "10.0.0.5", "192.168.1.1", "172.16.0.1", "169.254.169.254", "100.64.0.1",
                   "::1", "fe80::1", "fc00::1", "::ffff:127.0.0.1", "0.0.0.0", "224.0.0.1", "nonsense"):
            self.assertFalse(reader.is_public(ip), ip)

    def test_ip_literals_and_private_names_refused(self):
        for host in ("127.0.0.1", "[::1]", "8.8.8.8"):
            with self.assertRaises(reader.ReaderError):
                asyncio.run(reader.resolve_public(host.strip("[]")))
        with self.assertRaises(reader.ReaderError):
            asyncio.run(reader.resolve_public("localhost"))

    def test_scheme_and_port_refused(self):
        r = reader.Reader()
        async def go(u):
            try:
                await r._fetch(u)
            finally:
                await r.aclose()
        for u in ("file:///etc/passwd", "ftp://example.com/x", "https://example.com:8443/x", "https://user@example.com/"):
            r = reader.Reader()
            with self.assertRaises(reader.ReaderError, msg=u):
                asyncio.run(go(u))

    def test_decode(self):
        self.assertEqual(reader.decode("é".encode("latin-1"), "latin-1"), "é")
        self.assertEqual(reader.decode(b"<meta charset=bogus-x>ok", None).endswith("ok"), True)


if __name__ == "__main__":
    unittest.main()
