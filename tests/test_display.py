"""Display helper and its backend routes. Everything runs against a fake sysfs directory, a FIFO for the
touch device and a real Unix socket. No hardware, no root."""
import asyncio
import importlib.util
import json
import os
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient  # noqa: E402

from dashboard.app import create_app  # noqa: E402
from dashboard.config import Config  # noqa: E402
from dashboard.display import DisplayClient, DisplayRefused, DisplayUnavailable, is_local_request  # noqa: E402

spec = importlib.util.spec_from_file_location("display_helper", ROOT / "display" / "helper.py")
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)


def fake_bl(root: Path, brightness=30248, power=0, mx=87272) -> Path:
    d = root / "bl"
    d.mkdir()
    (d / "max_brightness").write_text(str(mx))
    (d / "brightness").write_text(str(brightness))
    (d / "bl_power").write_text(str(power))
    return d


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.bl = fake_bl(self.root)
        self.clock = Clock()
        self.ctl = helper.Controller(self.bl, self.root / "state" / "state.json", self.clock)
        self.ctl.touch_ok = True

    def tearDown(self):
        self.tmp.cleanup()

    def power(self):
        return (self.bl / "bl_power").read_text()

    def test_status(self):
        r = self.ctl.handle({"op": "status"})
        self.assertTrue(r["ok"])
        self.assertEqual((r["brightness_pct"], r["off"], r["touch_reader"]), (35, False, "ok"))

    def test_rejects_non_objects_unknown_ops_and_extra_fields(self):
        for bad in ([], "status", None, 5, {"op": 1}, {"op": "rm"}, {"op": "status", "path": "/etc"}, {"op": "off", "x": 1}, {}):
            self.assertFalse(self.ctl.handle(bad)["ok"], bad)
        self.assertEqual(self.power(), "0")

    def test_brightness_must_be_int_in_range(self):
        for bad in (4, 101, 0, -5, 50.0, "50", True, None, [50]):
            r = self.ctl.handle({"op": "set_brightness", "pct": bad})
            self.assertFalse(r["ok"], bad)
        self.assertEqual((self.bl / "brightness").read_text(), "30248")
        self.assertTrue(self.ctl.handle({"op": "set_brightness"})["ok"] is False)

    def test_brightness_written_and_saved(self):
        r = self.ctl.handle({"op": "set_brightness", "pct": 50})
        self.assertEqual(r["brightness_pct"], 50)
        self.assertEqual((self.bl / "brightness").read_text(), "43636")
        self.assertEqual(json.loads((self.root / "state" / "state.json").read_text()), {"pct": 50})
        self.assertEqual(helper.Controller(self.bl, self.root / "state" / "state.json").saved_pct, 50)

    def test_floor_value_is_accepted(self):
        self.assertTrue(self.ctl.handle({"op": "set_brightness", "pct": 5})["ok"])

    def test_off_needs_touch_reader(self):
        self.ctl.touch_ok = False
        self.assertFalse(self.ctl.handle({"op": "off"})["ok"])
        self.assertEqual(self.power(), "0")

    def test_off_leaves_brightness_and_wake_restores_power(self):
        self.assertTrue(self.ctl.handle({"op": "off"})["off"])
        self.assertEqual((self.power(), (self.bl / "brightness").read_text()), ("4", "30248"))
        self.assertFalse(self.ctl.handle({"op": "set_brightness", "pct": 60})["ok"])    # refused while off
        self.assertFalse(self.ctl.handle({"op": "wake"})["off"])
        self.assertEqual(self.power(), "0")

    def test_off_twice_keeps_original_guard_time(self):
        self.ctl.handle({"op": "off"})
        self.clock.t += 1
        self.ctl.handle({"op": "off"})
        self.assertEqual(self.ctl.off_since, 100.0)

    def test_off_is_undone_if_driver_does_not_accept_it(self):
        real = self.ctl._write
        self.ctl._write = lambda n, v: None if (n, v) == ("bl_power", "4") else real(n, v)
        r = self.ctl.handle({"op": "off"})
        self.assertFalse(r["ok"])
        self.assertFalse(self.ctl.off)
        self.assertEqual(self.power(), "0")

    def test_touch_inside_guard_time_does_not_wake(self):
        self.ctl.handle({"op": "off"})
        self.clock.t += 0.3
        self.ctl.touch_down()
        self.assertTrue(self.ctl.off)
        self.assertEqual(self.power(), "4")
        self.clock.t += 0.4
        self.ctl.touch_down()
        self.assertFalse(self.ctl.off)
        self.assertEqual(self.power(), "0")

    def test_touch_while_lit_changes_nothing(self):
        self.ctl.touch_down()
        self.assertEqual((self.power(), self.ctl.last_wake), ("0", None))

    def test_losing_touch_reader_wakes_the_panel(self):
        self.ctl.handle({"op": "off"})
        self.ctl.touch_lost()
        self.assertEqual((self.power(), self.ctl.off, self.ctl.touch_ok), ("0", False, False))
        self.assertFalse(self.ctl.handle({"op": "off"})["ok"])

    def test_restore_uses_saved_brightness_and_floor(self):
        self.ctl.handle({"op": "set_brightness", "pct": 80})
        self.ctl.handle({"op": "off"})
        (self.bl / "brightness").write_text("0")
        r = self.ctl.handle({"op": "restore"})
        self.assertEqual((r["off"], r["brightness_pct"], self.power()), (False, 80, "0"))

    def test_start_lit_fixes_off_and_dark_brightness(self):
        (self.bl / "bl_power").write_text("4")
        (self.bl / "brightness").write_text("0")
        self.ctl.start_lit()
        self.assertEqual(self.power(), "0")
        self.assertEqual((self.bl / "brightness").read_text(), "43636")      # default 50 %
        (self.bl / "brightness").write_text("20000")
        self.ctl.start_lit()
        self.assertEqual((self.bl / "brightness").read_text(), "20000")      # a visible value is left alone

    def test_corrupt_state_file_is_ignored(self):
        (self.root / "state").mkdir()
        for junk in ("not json", '{"pct": 3}', '{"pct": true}', '{"pct": "50"}', "[]"):
            (self.root / "state" / "state.json").write_text(junk)
            self.assertIsNone(helper.Controller(self.bl, self.root / "state" / "state.json").saved_pct, junk)

    def test_write_failure_is_reported_without_crashing(self):
        def boom(n, v):
            raise PermissionError(13, "denied")
        self.ctl._write = boom
        self.assertEqual(self.ctl.handle({"op": "wake"}), {"ok": False, "error": "hardware write failed"})


def ev(etype, code, value):
    return struct.pack("llHHi", 0, 0, etype, code, value)


class EventParsing(unittest.TestCase):
    def test_counts_only_touch_downs(self):
        buf = ev(1, 330, 1) + ev(3, 53, 100) + ev(1, 330, 0) + ev(1, 330, 1) + ev(1, 272, 1) + ev(0, 0, 0)
        self.assertEqual(helper.parse_events(buf), (2, b""))

    def test_partial_event_is_kept_for_next_read(self):
        whole = ev(1, 330, 1)
        downs, rest = helper.parse_events(whole + whole[:10])
        self.assertEqual((downs, rest), (1, whole[:10]))
        self.assertEqual(helper.parse_events(rest + whole[10:]), (1, b""))


class FakeServer:
    """Runs the real helper request handler on a real Unix socket in a background thread."""

    def __init__(self, ctl, path, allowed):
        self.ctl, self.path, self.allowed = ctl, path, allowed
        self.loop = asyncio.new_event_loop()
        ready = threading.Event()

        def run():
            asyncio.set_event_loop(self.loop)

            async def go():
                async def handler(r, w):
                    await helper.serve_client(self.ctl, self.allowed, r, w)
                self.server = await asyncio.start_unix_server(handler, path=str(self.path), limit=helper.MAX_REQUEST + 1)
                ready.set()
            self.loop.run_until_complete(go())
            self.loop.run_forever()
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        ready.wait(5)

    def stop(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.server.close()
        self.loop.close()


def raw_exchange(path, payload: bytes, close_write=False) -> bytes:
    import socket
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(5)
    s.connect(str(path))
    s.sendall(payload)
    if close_write:
        s.shutdown(socket.SHUT_WR)
    out = b""
    try:
        while chunk := s.recv(4096):
            out += chunk
    except (ConnectionError, OSError):
        pass
    s.close()
    return out


class SocketTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ctl = helper.Controller(fake_bl(self.root), self.root / "s.json")
        self.ctl.touch_ok = True
        self.sock = self.root / "d.sock"
        self.srv = FakeServer(self.ctl, self.sock, {os.getuid()})

    def tearDown(self):
        self.srv.stop()
        self.tmp.cleanup()

    def test_round_trip(self):
        out = json.loads(raw_exchange(self.sock, b'{"op":"status"}\n'))
        self.assertTrue(out["ok"])

    def test_wrong_user_gets_nothing_and_changes_nothing(self):
        other = FakeServer(self.ctl, self.root / "o.sock", {os.getuid() + 1})
        try:
            self.assertEqual(raw_exchange(self.root / "o.sock", b'{"op":"off"}\n'), b"")
            self.assertFalse(self.ctl.off)
        finally:
            other.stop()

    def test_bad_requests(self):
        for payload, close in ((b"not json\n", False), (b'{"op":"status"}', True), (b"[1]\n", False),
                               (b'{"op":"status","pad":"' + b"x" * 400 + b'"}\n', False), (b"\xff\xfe\n", False)):
            out = json.loads(raw_exchange(self.sock, payload, close))
            self.assertFalse(out["ok"], payload[:20])
        self.assertFalse(self.ctl.off)

    def test_client_class(self):
        async def go():
            c = DisplayClient(self.sock)
            self.assertTrue((await c.call("status"))["ok"])
            with self.assertRaises(DisplayRefused):
                await c.call("set_brightness", pct=1)
            with self.assertRaises(DisplayUnavailable):
                await DisplayClient(self.root / "missing.sock").call("status")
        asyncio.run(go())


class TouchReaderTests(unittest.TestCase):
    def test_wakes_on_touch_down_and_loses_node_on_eof(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            ctl = helper.Controller(fake_bl(root), root / "s.json", Clock())
            fifo = root / "touch"
            os.mkfifo(fifo)

            async def go():
                loop = asyncio.get_running_loop()
                reader = helper.TouchReader(ctl, loop, str(fifo))
                reader.open()
                self.assertTrue(ctl.touch_ok)
                w = os.open(fifo, os.O_WRONLY)
                ctl.handle({"op": "off"})
                ctl.clock.t += 1
                os.write(w, ev(3, 53, 5) + ev(1, 330, 1))
                for _ in range(50):
                    await asyncio.sleep(0.01)
                    if not ctl.off:
                        break
                self.assertFalse(ctl.off)
                self.assertEqual((ctl.bl / "bl_power").read_text(), "0")
                ctl.handle({"op": "off"})
                os.close(w)                                  # device disappears
                for _ in range(50):
                    await asyncio.sleep(0.01)
                    if not ctl.touch_ok:
                        break
                self.assertFalse(ctl.touch_ok)
                self.assertFalse(ctl.off)                    # woke because nobody could wake it by touch
                reader.close()
            asyncio.run(go())

    def test_missing_node_means_down(self):
        with tempfile.TemporaryDirectory() as t:
            ctl = helper.Controller(fake_bl(Path(t)), Path(t) / "s.json")

            async def go():
                r = helper.TouchReader(ctl, asyncio.get_running_loop(), str(Path(t) / "nope"))
                r.open()
                self.assertFalse(ctl.touch_ok)
                self.assertFalse(ctl.handle({"op": "off"})["ok"])
            asyncio.run(go())


class LocalRequestTests(unittest.TestCase):
    def test_rules(self):
        self.assertTrue(is_local_request("127.0.0.1", {}))
        self.assertTrue(is_local_request("::1", {}))
        self.assertFalse(is_local_request("100.64.0.5", {}))
        self.assertFalse(is_local_request(None, {}))
        self.assertFalse(is_local_request("127.0.0.1", {"x-forwarded-for": "100.64.0.5"}))
        self.assertFalse(is_local_request("127.0.0.1", {"tailscale-user-login": "a@b"}))
        self.assertFalse(is_local_request("127.0.0.1", {"Tailscale-User-Name": "a"}))


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ctl = helper.Controller(fake_bl(self.root), self.root / "s.json")
        self.ctl.touch_ok = True
        self.sock = self.root / "d.sock"
        self.srv = FakeServer(self.ctl, self.sock, {os.getuid()})
        cfg = Config(state_dir=self.root / "var", frontend_dir=self.root / "none", display_socket=self.sock,
                     allowed_hosts=("127.0.0.1:8750",))
        (self.root / "var").mkdir()
        self.app = create_app(cfg)
        self.good = {"Origin": "http://127.0.0.1:8750"}

    def tearDown(self):
        self.srv.stop()
        self.tmp.cleanup()

    def client(self, host="127.0.0.1"):
        return TestClient(self.app, base_url="http://127.0.0.1:8750", client=(host, 50000))

    def post(self, c, path, body=None, extra=None):
        tok = c.get("/api/session").json()["csrf"]
        return c.post(path, json=body or {}, headers={**self.good, "X-CSRF-Token": tok, **(extra or {})})

    def test_status_local_and_remote(self):
        with self.client() as c:
            d = c.get("/api/display").json()
            self.assertEqual((d["available"], d["local"], d["off"], d["brightness_pct"]), (True, True, False, 35))
        with self.client("100.64.0.5") as c:
            self.assertFalse(c.get("/api/display").json()["local"])

    def test_brightness_and_off_work_locally(self):
        with self.client() as c:
            r = self.post(c, "/api/display/brightness", {"pct": 60})
            self.assertEqual((r.status_code, r.json()["brightness_pct"]), (200, 60))
            self.assertTrue(self.post(c, "/api/display/off").json()["off"])
            self.assertEqual((self.ctl.bl / "bl_power").read_text(), "4")
            self.assertFalse(self.post(c, "/api/display/wake").json()["off"])

    def test_remote_can_wake_but_not_dim_or_turn_off(self):
        with self.client("100.64.0.5") as c:
            self.assertEqual(self.post(c, "/api/display/off").status_code, 403)
            self.assertEqual(self.post(c, "/api/display/brightness", {"pct": 10}).status_code, 403)
            self.assertEqual(self.post(c, "/api/display/wake").status_code, 200)
        with self.client() as c:           # loopback peer, but behind a proxy such as tailscale serve
            for hdr in ({"X-Forwarded-For": "100.64.0.5"}, {"Tailscale-User-Login": "x@y"}):
                self.assertEqual(self.post(c, "/api/display/off", extra=hdr).status_code, 403, hdr)
        self.assertFalse(self.ctl.off)

    def test_validation_and_csrf(self):
        with self.client() as c:
            for bad in ({"pct": "50"}, {"pct": 50.5}, {"pct": True}, {}, {"pct": 3}, {"pct": 101}):
                self.assertIn(self.post(c, "/api/display/brightness", bad).status_code, (409, 422), bad)
            self.assertEqual(c.post("/api/display/off", json={}, headers=self.good).status_code, 403)   # no CSRF token
        self.assertEqual((self.ctl.bl / "brightness").read_text(), "30248")

    def test_helper_down_is_reported_not_faked(self):
        self.srv.stop()
        self.srv = FakeServer(self.ctl, self.root / "other.sock", {os.getuid()})
        with self.client() as c:
            d = c.get("/api/display").json()
            self.assertFalse(d["available"])
            self.assertIn("not reachable", d["reason"])
            self.assertEqual(self.post(c, "/api/display/off").status_code, 503)
            self.assertEqual(self.post(c, "/api/display/wake").status_code, 503)

    def test_helper_refusal_becomes_409(self):
        self.ctl.touch_ok = False
        with self.client() as c:
            r = self.post(c, "/api/display/off")
            self.assertEqual(r.status_code, 409)
            self.assertIn("touch", r.json()["detail"])


class ProcessTests(unittest.TestCase):
    """Starts the real helper script as a subprocess against fake paths."""

    def test_sigterm_and_restart_leave_the_panel_lit(self):
        import signal
        import subprocess
        import time
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            bl = fake_bl(root)
            os.mkfifo(root / "touch")
            env = {"PATH": os.environ["PATH"], "DASH_BL_DIR": str(bl), "DASH_TOUCH": str(root / "touch"),
                   "DASH_SOCK": str(root / "d.sock"), "DASH_STATE": str(root / "st" / "state.json"),
                   "DASH_ALLOWED_USERS": "root"}
            (bl / "bl_power").write_text("4")                      # a previous run died while dark
            proc = subprocess.Popen([sys.executable, "-I", str(ROOT / "display" / "helper.py")], env=env,
                                    stderr=subprocess.DEVNULL)
            try:
                for _ in range(100):
                    if (root / "d.sock").exists():
                        break
                    time.sleep(0.05)
                self.assertEqual((bl / "bl_power").read_text(), "0")        # start-up lit the panel
                self.assertEqual(oct((root / "d.sock").stat().st_mode & 0o777), "0o660")
                # This test process is not uid 0 / "root", so the helper must refuse it.
                if os.getuid() != 0:
                    self.assertEqual(raw_exchange(root / "d.sock", b'{"op":"off"}\n'), b"")
                (bl / "bl_power").write_text("4")                           # simulate "off" without going through the socket
                proc.send_signal(signal.SIGTERM)
                self.assertEqual(proc.wait(10), 0)
                self.assertEqual((bl / "bl_power").read_text(), "0")        # exit lit the panel
            finally:
                if proc.poll() is None:
                    proc.kill()


if __name__ == "__main__":
    unittest.main()
