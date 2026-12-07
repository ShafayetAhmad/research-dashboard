#!/usr/bin/env python3
"""One-time Google sign-in for the dashboard. Run it as yourself, in your own session:

    python3 scripts/google-auth.py            sign in and save the refresh token to secrets/google_token.json
    python3 scripts/google-auth.py --status   show whether the files exist and their permissions (reads no secrets)

What happens: the script prints a link. You open it in your normal browser, sign in to Google there and approve the three
read-only permissions. Google sends the browser back to this machine (http://127.0.0.1:<port>), where this script catches the
one-time code and exchanges it for a refresh token. Your password never reaches this script.
Nothing secret is printed. The token file is written with mode 600. Revoke at https://myaccount.google.com/permissions

Standard library only. Needs secrets/google_client.json (OAuth client of type "Desktop app", mode 600).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import http.server
import json
import os
import secrets
import stat
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT_FILE = ROOT / "secrets" / "google_client.json"
TOKEN_FILE = ROOT / "secrets" / "google_token.json"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPES = (
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/tasks.readonly",
)
WAIT_SECONDS = 300


class AuthError(Exception):
    pass


def load_client(path: Path) -> tuple[str, str]:
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        raise AuthError(f"{path} not found. See README.md, section \"Google Calendar, Gmail and Tasks\".") from None
    except (OSError, ValueError):
        raise AuthError(f"{path} is not readable JSON.") from None
    creds = data.get("installed") if isinstance(data, dict) else None
    if not isinstance(creds, dict):
        raise AuthError('The client file has no "installed" section. Create the client as application type "Desktop app".')
    cid, secret = creds.get("client_id"), creds.get("client_secret")
    if not (isinstance(cid, str) and cid and isinstance(secret, str) and secret):
        raise AuthError("The client file has no client_id / client_secret.")
    return cid, secret


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def build_auth_url(client_id: str, redirect_uri: str, state: str, challenge: str) -> str:
    q = {"client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code", "scope": " ".join(SCOPES),
         "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
         "access_type": "offline", "prompt": "consent"}
    return AUTH_URL + "?" + urllib.parse.urlencode(q)


def missing_scopes(granted: object) -> list[str]:
    """Google lets people untick individual permissions. Return the ones that were not granted."""
    have = set(str(granted or "").split())
    return [s for s in SCOPES if s not in have]


class Catcher(http.server.BaseHTTPRequestHandler):
    """Accepts exactly one valid callback. Everything else gets a 404 and is ignored."""
    result: dict = {}
    expected_state = ""
    done = threading.Event()

    def log_message(self, *a):   # no access log: the request line carries the one-time code
        pass

    def _page(self, code: int, text: str) -> None:
        body = f"<!doctype html><meta charset=utf-8><title>Dashboard sign-in</title><p>{text}</p>".encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path != "/" or "state" not in q:
            return self._page(404, "Not found.")
        if not secrets.compare_digest(q["state"][0], self.expected_state):
            return self._page(400, "Wrong state. Start again from the terminal.")
        if "error" in q:
            Catcher.result = {"error": q["error"][0][:60]}
            self._page(200, "Sign-in was not completed. You can close this tab.")
        elif "code" in q:
            Catcher.result = {"code": q["code"][0]}
            self._page(200, "Done. You can close this tab and return to the terminal.")
        else:
            return self._page(400, "No code.")
        Catcher.done.set()


def exchange(code: str, verifier: str, redirect_uri: str, client_id: str, client_secret: str, opener=urllib.request.urlopen) -> dict:
    data = urllib.parse.urlencode({"code": code, "code_verifier": verifier, "client_id": client_id, "client_secret": client_secret,
                                   "redirect_uri": redirect_uri, "grant_type": "authorization_code"}).encode()
    req = urllib.request.Request(TOKEN_URL, data=data, method="POST")
    try:
        with opener(req, timeout=20) as r:
            body = json.loads(r.read(100_000))
    except urllib.error.HTTPError as e:
        raise AuthError(f"Google refused the code (HTTP {e.code}). Start again.") from None
    except (urllib.error.URLError, OSError, ValueError):
        raise AuthError("Could not reach Google to finish sign-in.") from None
    if not isinstance(body, dict) or not isinstance(body.get("refresh_token"), str) or not body["refresh_token"]:
        raise AuthError("Google returned no refresh token. Remove the app at https://myaccount.google.com/permissions and run again.")
    return body


def save_token(path: Path, body: dict) -> None:
    out = {"refresh_token": body["refresh_token"], "scope": str(body.get("scope", "")),
           "created": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    path.parent.mkdir(mode=0o700, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(out, fh)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def mode_of(path: Path) -> str:
    try:
        return oct(stat.S_IMODE(path.stat().st_mode))[2:]
    except FileNotFoundError:
        return "missing"


def status() -> int:
    for p in (CLIENT_FILE, TOKEN_FILE):
        m = mode_of(p)
        note = "" if m in ("600", "missing") else "   <- should be 600: chmod 600 " + str(p)
        print(f"{p.relative_to(ROOT)}: {m}{note}")
    return 0


def sign_in(force: bool) -> int:
    if TOKEN_FILE.exists() and not force:
        print(f"{TOKEN_FILE.relative_to(ROOT)} already exists. Use --force to replace it.", file=sys.stderr)
        return 2
    cid, secret = load_client(CLIENT_FILE)
    if mode_of(CLIENT_FILE) != "600":
        print(f"Warning: tighten the client file first: chmod 600 {CLIENT_FILE}", file=sys.stderr)
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(24)
    Catcher.expected_state, Catcher.result = state, {}
    Catcher.done = threading.Event()
    srv = http.server.HTTPServer(("127.0.0.1", 0), Catcher)       # loopback only, random free port
    redirect = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print("Open this link in your normal browser and approve the three read-only permissions:\n")
    print(build_auth_url(cid, redirect, state, challenge))
    print("\nGoogle will warn that the app is not verified. That is expected for your own project: Advanced, then Continue.")
    print(f"Waiting up to {WAIT_SECONDS // 60} minutes for you to finish...")
    try:
        got = Catcher.done.wait(WAIT_SECONDS)
    except KeyboardInterrupt:
        got = False
    srv.shutdown()
    if not got:
        print("Timed out or cancelled. Nothing was saved.", file=sys.stderr)
        return 1
    if "error" in Catcher.result:
        print(f"Google reported: {Catcher.result['error']}. Nothing was saved.", file=sys.stderr)
        return 1
    body = exchange(Catcher.result["code"], verifier, redirect, cid, secret)
    lacking = missing_scopes(body.get("scope"))
    if lacking:
        print("Not saved. These permissions were not granted:", file=sys.stderr)
        for s in lacking:
            print("  " + s.rsplit("/", 1)[-1], file=sys.stderr)
        print("Run again and leave all three boxes ticked.", file=sys.stderr)
        return 1
    save_token(TOKEN_FILE, body)
    print(f"Saved {TOKEN_FILE.relative_to(ROOT)} (mode 600). The token was not printed.")
    print("Next: sudo ./install.sh google")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="One-time Google sign-in for the dashboard (read-only scopes).")
    ap.add_argument("--status", action="store_true", help="show file permissions only")
    ap.add_argument("--force", action="store_true", help="replace an existing token file")
    a = ap.parse_args(argv)
    try:
        return status() if a.status else sign_in(a.force)
    except AuthError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
