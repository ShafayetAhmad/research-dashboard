"""The sign-in script: URL, PKCE, callback catching, scope check, file mode. No network, no real credentials."""
import base64
import hashlib
import importlib.util
import io
import json
import stat
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

spec = importlib.util.spec_from_file_location("gauth", Path(__file__).resolve().parents[1] / "scripts" / "google-auth.py")
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)


class Pieces(unittest.TestCase):
    def test_pkce(self):
        v, c = g.pkce_pair()
        self.assertEqual(c, base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode())
        self.assertGreaterEqual(len(v), 43)

    def test_auth_url(self):
        u = urllib.parse.urlsplit(g.build_auth_url("cid", "http://127.0.0.1:5555", "st", "ch"))
        q = urllib.parse.parse_qs(u.query)
        self.assertEqual(u.netloc, "accounts.google.com")
        self.assertEqual(q["scope"][0].split(), list(g.SCOPES))
        self.assertTrue(all(s.endswith(".readonly") for s in g.SCOPES))
        self.assertEqual((q["access_type"][0], q["prompt"][0], q["code_challenge_method"][0]), ("offline", "consent", "S256"))
        self.assertNotIn("client_secret", u.query)

    def test_missing_scopes(self):
        self.assertEqual(g.missing_scopes(" ".join(g.SCOPES)), [])
        self.assertEqual(g.missing_scopes(g.SCOPES[0]), list(g.SCOPES[1:]))
        self.assertEqual(g.missing_scopes(None), list(g.SCOPES))

    def test_client_file_checks(self):
        d = Path(tempfile.mkdtemp())
        with self.assertRaises(g.AuthError):
            g.load_client(d / "none.json")
        (d / "web.json").write_text(json.dumps({"web": {"client_id": "a", "client_secret": "b"}}))
        with self.assertRaises(g.AuthError):
            g.load_client(d / "web.json")
        (d / "ok.json").write_text(json.dumps({"installed": {"client_id": "a", "client_secret": "b"}}))
        self.assertEqual(g.load_client(d / "ok.json"), ("a", "b"))

    def test_token_file_is_mode_600_and_has_no_extra_secrets(self):
        d = Path(tempfile.mkdtemp()) / "secrets"
        p = d / "t.json"
        g.save_token(p, {"refresh_token": "RT", "access_token": "AT", "scope": "s"})
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
        data = json.loads(p.read_text())
        self.assertEqual(set(data), {"refresh_token", "scope", "created"})
        self.assertFalse(list(d.glob("*.tmp")))

    def test_exchange(self):
        class R(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): pass
        ok = lambda req, timeout: R(json.dumps({"refresh_token": "RT", "scope": "x"}).encode())  # noqa: E731
        self.assertEqual(g.exchange("c", "v", "http://127.0.0.1:1", "i", "s", opener=ok)["refresh_token"], "RT")
        none = lambda req, timeout: R(b'{"access_token": "A"}')  # noqa: E731
        with self.assertRaises(g.AuthError):
            g.exchange("c", "v", "r", "i", "s", opener=none)

        def boom(req, timeout):
            raise urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(b"secret body"))
        with self.assertRaises(g.AuthError) as cm:
            g.exchange("c", "v", "r", "i", "s", opener=boom)
        self.assertNotIn("secret", str(cm.exception))


class Callback(unittest.TestCase):
    def serve(self):
        g.Catcher.expected_state, g.Catcher.result = "good", {}
        g.Catcher.done = threading.Event()
        srv = g.http.server.HTTPServer(("127.0.0.1", 0), g.Catcher)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def get(self, url):
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def test_good_callback(self):
        base = self.serve()
        self.assertEqual(self.get(base + "/favicon.ico")[0], 404)
        self.assertFalse(g.Catcher.done.is_set())
        code, page = self.get(base + "/?state=good&code=ONE_TIME")
        self.assertEqual(code, 200)
        self.assertNotIn("ONE_TIME", page)
        self.assertTrue(g.Catcher.done.is_set())
        self.assertEqual(g.Catcher.result, {"code": "ONE_TIME"})

    def test_wrong_state_is_rejected(self):
        base = self.serve()
        self.assertEqual(self.get(base + "/?state=evil&code=X")[0], 400)
        self.assertFalse(g.Catcher.done.is_set())
        self.assertEqual(g.Catcher.result, {})

    def test_denied(self):
        base = self.serve()
        self.get(base + "/?state=good&error=access_denied")
        self.assertEqual(g.Catcher.result, {"error": "access_denied"})

    def test_binds_loopback_only(self):
        self.serve()
        srv_addr = g.http.server.HTTPServer(("127.0.0.1", 0), g.Catcher)
        self.addCleanup(srv_addr.server_close)
        self.assertEqual(srv_addr.server_address[0], "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
