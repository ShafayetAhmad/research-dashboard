"""Google OAuth client: refresh, sign-in-needed, host allow-list, GET only, no secrets in errors."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from dashboard.google import GoogleApi, GoogleAuth, NotConnected, SignInNeeded  # noqa: E402
from dashboard.httpclient import FetchError  # noqa: E402

SECRET = "s3cr3t-refresh-token"


def run(coro):
    return asyncio.run(coro)


class Env:
    def __init__(self, handler, files=True):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.client_path, self.token_path = d / "client.json", d / "token.json"
        if files:
            self.client_path.write_text(json.dumps({"installed": {"client_id": "cid", "client_secret": "csec"}}))
            self.token_path.write_text(json.dumps({"refresh_token": SECRET}))
        self.requests = []

        def wrapped(req):
            self.requests.append(req)
            return handler(req)
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(wrapped))
        self.auth = GoogleAuth(self.client_path, self.token_path, client=self.http)
        self.api = GoogleApi(self.auth, client=self.http)


def ok_token(req):
    if req.url.host == "oauth2.googleapis.com":
        return httpx.Response(200, json={"access_token": "AT1", "expires_in": 3600})
    return httpx.Response(200, json={"items": []})


class AuthTests(unittest.TestCase):
    def test_missing_files_means_not_connected(self):
        e = Env(ok_token, files=False)
        self.assertFalse(e.auth.connected())
        with self.assertRaises(NotConnected):
            run(e.auth.access_token())
        self.assertEqual(e.requests, [])

    def test_refresh_then_cached(self):
        e = Env(ok_token)
        self.assertEqual(run(e.auth.access_token()), "AT1")
        self.assertEqual(run(e.auth.access_token()), "AT1")
        self.assertEqual(len(e.requests), 1)
        self.assertIn(b"grant_type=refresh_token", e.requests[0].content)

    def test_invalid_grant_is_sign_in_needed_without_leaking(self):
        e = Env(lambda r: httpx.Response(400, json={"error": "invalid_grant", "error_description": SECRET}))
        with self.assertRaises(SignInNeeded) as cm:
            run(e.auth.access_token())
        self.assertNotIn(SECRET, str(cm.exception))

    def test_other_token_errors_are_plain(self):
        e = Env(lambda r: httpx.Response(500, text=SECRET))
        with self.assertRaises(FetchError) as cm:
            run(e.auth.access_token())
        self.assertEqual(str(cm.exception), "HTTP 500 from oauth2.googleapis.com")

    def test_malformed_token_response(self):
        for body in ({}, {"access_token": "x", "expires_in": 5}, {"access_token": "", "expires_in": 3600}):
            e = Env(lambda r, b=body: httpx.Response(200, json=b))
            with self.assertRaises(FetchError):
                run(e.auth.access_token())

    def test_token_endpoint_is_constant(self):
        e = Env(ok_token)
        e.client_path.write_text(json.dumps({"installed": {"client_id": "c", "client_secret": "s",
                                                           "token_uri": "https://evil.example/token"}}))
        run(e.auth.access_token())
        self.assertEqual(e.requests[0].url.host, "oauth2.googleapis.com")

    def test_incomplete_files(self):
        e = Env(ok_token)
        e.token_path.write_text("{}")
        with self.assertRaises(FetchError):
            run(e.auth.access_token())


class ApiTests(unittest.TestCase):
    def test_get_sends_bearer_and_returns_json(self):
        e = Env(ok_token)
        out = run(e.api.get_json("https://www.googleapis.com/calendar/v3/users/me/calendarList", {"maxResults": 5}))
        self.assertEqual(out, {"items": []})
        api_req = e.requests[-1]
        self.assertEqual(api_req.method, "GET")
        self.assertEqual(api_req.headers["authorization"], "Bearer AT1")

    def test_other_hosts_and_http_are_refused_before_any_request(self):
        e = Env(ok_token)
        for url in ("https://evil.example/x", "http://www.googleapis.com/x", "https://www.googleapis.com.evil.example/x",
                    "https://user@evil.example/"):
            with self.assertRaises(FetchError):
                run(e.api.get_json(url))
        self.assertEqual(e.requests, [])

    def test_401_refreshes_once_then_succeeds(self):
        calls = {"n": 0}

        def h(req):
            if req.url.host == "oauth2.googleapis.com":
                calls["n"] += 1
                return httpx.Response(200, json={"access_token": f"AT{calls['n']}", "expires_in": 3600})
            return httpx.Response(401) if req.headers["authorization"] == "Bearer AT1" else httpx.Response(200, json={"ok": 1})
        e = Env(h)
        self.assertEqual(run(e.api.get_json("https://www.googleapis.com/x")), {"ok": 1})
        self.assertEqual(calls["n"], 2)

    def test_persistent_401_gives_up(self):
        e = Env(lambda r: httpx.Response(200, json={"access_token": "A", "expires_in": 3600}) if r.url.host == "oauth2.googleapis.com" else httpx.Response(401))
        with self.assertRaises(FetchError) as cm:
            run(e.api.get_json("https://www.googleapis.com/x"))
        self.assertIn("401", str(cm.exception))

    def test_errors_never_hold_token_or_body(self):
        def h(req):
            return ok_token(req) if req.url.host == "oauth2.googleapis.com" else httpx.Response(403, text="private body " + SECRET)
        e = Env(h)
        with self.assertRaises(FetchError) as cm:
            run(e.api.get_json("https://gmail.googleapis.com/gmail/v1/users/me/messages"))
        self.assertEqual(str(cm.exception), "HTTP 403 from gmail.googleapis.com")

    def test_oversize_and_bad_json(self):
        def big(req):
            return ok_token(req) if req.url.host == "oauth2.googleapis.com" else httpx.Response(200, content=b"x" * (3 * 1024 * 1024))
        with self.assertRaises(FetchError):
            run(Env(big).api.get_json("https://www.googleapis.com/x"))

        def junk(req):
            return ok_token(req) if req.url.host == "oauth2.googleapis.com" else httpx.Response(200, content=b"<html>")
        with self.assertRaises(FetchError):
            run(Env(junk).api.get_json("https://www.googleapis.com/x"))

        def arr(req):
            return ok_token(req) if req.url.host == "oauth2.googleapis.com" else httpx.Response(200, content=b"[1]")
        with self.assertRaises(FetchError):
            run(Env(arr).api.get_json("https://www.googleapis.com/x"))


if __name__ == "__main__":
    unittest.main()
