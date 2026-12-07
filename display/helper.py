#!/usr/bin/python3 -I
"""Display helper: the only component that touches the backlight or the touchscreen.

Runs as user dashctl. Accepts a fixed list of operations as one JSON line over a Unix socket.
Nothing in a request is ever used as a path, a command or a format string.

  status                       -> brightness, off, touch reader state
  set_brightness {"pct": 5-100}
  off                          -> bl_power=4 (refused unless the touch reader is alive)
  wake                         -> bl_power=0
  restore                      -> bl_power=0 and the saved brightness

While the panel is off, a touch-down on the touchscreen (read-only, no grab) wakes it.
Start-up and every exit path leave the panel lit.
"""
from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import pwd
import signal
import socket
import struct
import sys
import time
from pathlib import Path

log = logging.getLogger("dashboard-display")

# DASH_BL_DIR is set by the systemd unit from BACKLIGHT in /etc/dashboard/hardware.conf.
# The other environment overrides exist for the unit tests only.
BL_DIR = Path(os.environ.get("DASH_BL_DIR", "/sys/class/backlight/intel_backlight"))
TOUCH_NODE = os.environ.get("DASH_TOUCH", "/dev/input/dash-touch")
SOCK_PATH = os.environ.get("DASH_SOCK", "/run/dashboard/display.sock")
STATE_FILE = Path(os.environ.get("DASH_STATE", "/var/lib/dashboard-display/state.json"))

MIN_PCT, MAX_PCT, DEFAULT_PCT = 5, 100, 50
POWER_ON, POWER_OFF = "0", "4"        # bl_power values (FB_BLANK_UNBLANK, FB_BLANK_POWERDOWN)
IGNORE_AFTER_OFF_S = 0.6              # the finger that pressed "Screen off" must not wake the panel
MAX_REQUEST = 256
REQUEST_TIMEOUT_S = 2.0
REOPEN_EVERY_S = 5.0

EV_KEY, BTN_TOUCH = 1, 330
EVENT = struct.Struct("llHHi")        # struct input_event on 64-bit Linux

OPS = {"status": set(), "set_brightness": {"pct"}, "off": set(), "wake": set(), "restore": set()}


class Controller:
    """All decisions live here so they can be tested without sockets or devices."""

    def __init__(self, bl_dir: Path = BL_DIR, state_file: Path = STATE_FILE, clock=time.monotonic):
        self.bl = Path(bl_dir)
        self.state_file = Path(state_file)
        self.clock = clock
        self.max = int((self.bl / "max_brightness").read_text())
        self.off = False
        self.off_since = 0.0
        self.last_wake: float | None = None
        self.touch_ok = False
        self.saved_pct = self._load_pct()

    # --- sysfs ------------------------------------------------------------------------------
    def _write(self, name: str, value: str) -> None:
        (self.bl / name).write_text(value)

    def _read_int(self, name: str) -> int:
        return int((self.bl / name).read_text().strip())

    def _pct(self, raw: int) -> int:
        return round(raw * 100 / self.max)

    def _raw(self, pct: int) -> int:
        return max(1, round(self.max * pct / 100))

    def _load_pct(self) -> int | None:
        try:
            v = json.loads(self.state_file.read_text()).get("pct")
            return v if isinstance(v, int) and not isinstance(v, bool) and MIN_PCT <= v <= MAX_PCT else None
        except (OSError, ValueError, AttributeError):
            return None

    def _save_pct(self, pct: int) -> None:
        self.saved_pct = pct
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps({"pct": pct}))
            os.replace(tmp, self.state_file)
        except OSError as exc:
            log.warning("could not save brightness state: %s", exc.strerror)

    # --- lifecycle --------------------------------------------------------------------------
    def start_lit(self) -> None:
        """Called at start-up: panel on, brightness at least the floor. A lower brightness is never kept."""
        self._write("bl_power", POWER_ON)
        self.off = False
        if self._pct(self._read_int("brightness")) < MIN_PCT:
            self._write("brightness", str(self._raw(self.saved_pct or DEFAULT_PCT)))

    def shutdown_lit(self) -> None:
        try:
            self._write("bl_power", POWER_ON)
        except OSError as exc:
            log.error("could not light the panel on exit: %s", exc.strerror)
        self.off = False

    # --- operations -------------------------------------------------------------------------
    def handle(self, req: object) -> dict:
        if not isinstance(req, dict):
            return _err("request must be a JSON object")
        op = req.get("op")
        if not isinstance(op, str) or op not in OPS:
            log.warning("rejected unknown op")
            return _err("unknown op")
        extra = set(req) - {"op"} - OPS[op]
        if extra:
            log.warning("rejected op %s with unexpected fields", op)
            return _err("unexpected fields")
        try:
            return getattr(self, "op_" + op)(req)
        except OSError as exc:
            log.error("op %s failed: %s", op, errno.errorcode.get(exc.errno or 0, "OSError"))
            return _err("hardware write failed")

    def op_status(self, _req: dict) -> dict:
        return {"ok": True, "brightness_pct": self._pct(self._read_int("brightness")), "min_pct": MIN_PCT,
                "off": self.off, "touch_reader": "ok" if self.touch_ok else "down", "last_wake": self.last_wake}

    def op_set_brightness(self, req: dict) -> dict:
        pct = req.get("pct")
        if isinstance(pct, bool) or not isinstance(pct, int) or not MIN_PCT <= pct <= MAX_PCT:
            return _err(f"pct must be an integer from {MIN_PCT} to {MAX_PCT}")
        if self.off:
            return _err("screen is off")
        self._write("brightness", str(self._raw(pct)))
        self._save_pct(pct)
        return self.op_status({})

    def op_off(self, _req: dict) -> dict:
        if not self.touch_ok:
            return _err("touch reader is not running, so the screen could not be woken by touch")
        if not self.off:
            self._write("bl_power", POWER_OFF)
            if self._read_int("bl_power") != int(POWER_OFF):      # the driver did not accept it
                self._write("bl_power", POWER_ON)
                return _err("panel did not accept power-off")
            self.off, self.off_since = True, self.clock()
            log.info("screen off")
        return self.op_status({})

    def op_wake(self, _req: dict) -> dict:
        self._wake("request")
        return self.op_status({})

    def op_restore(self, _req: dict) -> dict:
        self._write("bl_power", POWER_ON)
        self.off = False
        pct = self.saved_pct or DEFAULT_PCT
        self._write("brightness", str(self._raw(max(pct, MIN_PCT))))
        self.last_wake = time.time()
        log.info("restored")
        return self.op_status({})

    def _wake(self, why: str) -> None:
        self._write("bl_power", POWER_ON)
        if self.off:
            log.info("screen on (%s)", why)
        self.off = False
        self.last_wake = time.time()

    # --- touch ------------------------------------------------------------------------------
    def touch_down(self) -> None:
        if self.off and self.clock() - self.off_since >= IGNORE_AFTER_OFF_S:
            try:
                self._wake("touch")
            except OSError as exc:
                log.error("touch wake failed: %s", exc.strerror)

    def touch_lost(self) -> None:
        self.touch_ok = False
        if self.off:                                             # nobody could wake it by touch now
            log.warning("touch reader lost while off: waking")
            try:
                self._wake("touch reader lost")
            except OSError as exc:
                log.error("wake failed: %s", exc.strerror)


def _err(msg: str) -> dict:
    return {"ok": False, "error": msg}


def parse_events(buf: bytes) -> tuple[int, bytes]:
    """Count BTN_TOUCH touch-downs in a buffer of input_event structs. Returns (downs, leftover bytes)."""
    downs, n = 0, len(buf) - len(buf) % EVENT.size
    for off in range(0, n, EVENT.size):
        _s, _us, etype, code, value = EVENT.unpack_from(buf, off)
        if etype == EV_KEY and code == BTN_TOUCH and value == 1:
            downs += 1
    return downs, buf[n:]


class TouchReader:
    """Reads the touch node without grabbing it. Reopens when the node goes away."""

    def __init__(self, ctl: Controller, loop: asyncio.AbstractEventLoop, path: str = TOUCH_NODE):
        self.ctl, self.loop, self.path = ctl, loop, path
        self.fd: int | None = None
        self.rest = b""

    def open(self) -> None:
        try:
            self.fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError as exc:
            self.fd = None
            log.warning("cannot open touch node: %s", errno.errorcode.get(exc.errno or 0, "OSError"))
            return
        self.rest = b""
        self.loop.add_reader(self.fd, self._readable)
        self.ctl.touch_ok = True
        log.info("touch reader running")

    def _close(self) -> None:
        if self.fd is not None:
            self.loop.remove_reader(self.fd)
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None
        self.ctl.touch_lost()

    def _readable(self) -> None:
        try:
            data = os.read(self.fd, 4096)  # type: ignore[arg-type]
        except BlockingIOError:
            return
        except OSError:
            self._close()
            return
        if not data:                                             # EOF: device gone
            self._close()
            return
        downs, self.rest = parse_events(self.rest + data)
        for _ in range(downs):
            self.ctl.touch_down()

    async def keep_open(self) -> None:
        while True:
            if self.fd is None:
                self.open()
            await asyncio.sleep(REOPEN_EVERY_S)

    def close(self) -> None:
        if self.fd is not None:
            self.loop.remove_reader(self.fd)
            os.close(self.fd)
            self.fd = None


def peer_uid(writer: asyncio.StreamWriter) -> int | None:
    sock = writer.get_extra_info("socket")
    try:
        _pid, uid, _gid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
        return uid
    except (OSError, AttributeError, struct.error):
        return None


def allowed_uids() -> set[int]:
    uids = {0}
    for name in os.environ.get("DASH_ALLOWED_USERS", "dashboard").split(","):
        try:
            uids.add(pwd.getpwnam(name).pw_uid)
        except KeyError:
            log.warning("allowed user %r does not exist", name)
    return uids


async def serve_client(ctl: Controller, allowed: set[int], reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        uid = peer_uid(writer)
        if uid is None or uid not in allowed:
            log.warning("rejected connection from uid %s", uid)
            return
        try:
            line = await asyncio.wait_for(reader.readuntil(b"\n"), REQUEST_TIMEOUT_S)
            if len(line) > MAX_REQUEST:
                raise ValueError
            resp = ctl.handle(json.loads(line))
        except asyncio.LimitOverrunError:
            resp = _err("request too long")
        except asyncio.IncompleteReadError:
            resp = _err("request must end with a newline")
        except (asyncio.TimeoutError, ValueError):
            resp = _err("bad request")
        writer.write((json.dumps(resp, separators=(",", ":")) + "\n").encode())
        await asyncio.wait_for(writer.drain(), REQUEST_TIMEOUT_S)
    except (ConnectionError, asyncio.TimeoutError):
        pass
    finally:
        writer.close()


async def run() -> None:
    ctl = Controller()
    ctl.start_lit()
    loop = asyncio.get_running_loop()
    touch = TouchReader(ctl, loop)
    touch.open()
    allowed = allowed_uids()

    async def handler(r, w):
        await serve_client(ctl, allowed, r, w)

    if os.environ.get("LISTEN_FDS") == "1" and os.environ.get("LISTEN_PID") == str(os.getpid()):
        sock = socket.socket(fileno=3)                           # systemd socket activation: it set owner and mode
        server = await asyncio.start_unix_server(handler, sock=sock, limit=MAX_REQUEST + 1)
    else:                                                        # direct start (development, tests)
        old = os.umask(0o117)
        try:
            Path(SOCK_PATH).unlink(missing_ok=True)
            server = await asyncio.start_unix_server(handler, path=SOCK_PATH, limit=MAX_REQUEST + 1)
        finally:
            os.umask(old)
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        loop.add_signal_handler(sig, stop.set)
    keeper = asyncio.create_task(touch.keep_open())
    log.info("display helper ready (max brightness %s)", ctl.max)
    try:
        await stop.wait()
    finally:
        keeper.cancel()
        server.close()
        touch.close()
        ctl.shutdown_lit()
        log.info("display helper stopped, panel lit")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)
    try:
        asyncio.run(run())
    except OSError as exc:
        log.error("fatal: %s", exc)
        try:
            Path(BL_DIR / "bl_power").write_text(POWER_ON)
        except OSError:
            pass
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
