"""Install pieces that can be tested without root: backup script, dashboardctl, unit files, hardware.conf rendering."""
import importlib.machinery
import importlib.util
import os
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(path: Path, name: str):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


backup_db = load(ROOT / "scripts" / "backup-db.py", "backup_db")
ctl = load(ROOT / "scripts" / "dashboardctl", "dashboardctl")
render = load(ROOT / "deploy" / "render.py", "render")
EXAMPLE_HW = render.parse((ROOT / "deploy" / "hardware.conf.example").read_text())


def make_db(path: Path, rows=3) -> None:
    c = sqlite3.connect(path)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, text TEXT)")
    c.executemany("INSERT INTO tasks (text) VALUES (?)", [(f"task {i}",) for i in range(rows)])
    c.commit()
    c.close()


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.src = self.root / "dashboard.db"
        self.dest = self.root / "backups"
        make_db(self.src)

    def tearDown(self):
        self.tmp.cleanup()

    def test_copy_is_sound_private_and_has_the_data(self):
        out = backup_db.backup(self.src, self.dest, 14)
        self.assertRegex(out.name, r"^dashboard-\d{8}\.db$")
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)
        c = sqlite3.connect(out)
        self.assertEqual(c.execute("SELECT count(*) FROM tasks").fetchone()[0], 3)
        self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        c.close()
        self.assertEqual([p.name for p in self.dest.iterdir()], [out.name])      # no temp file left

    def test_works_while_the_backend_holds_the_database_open(self):
        live = sqlite3.connect(self.src)
        live.execute("INSERT INTO tasks (text) VALUES ('written after open')")      # uncommitted + WAL in use
        live.commit()
        out = backup_db.backup(self.src, self.dest, 14)
        c = sqlite3.connect(out)
        self.assertEqual(c.execute("SELECT count(*) FROM tasks").fetchone()[0], 4)
        c.close()
        live.close()

    def test_source_is_not_modified(self):
        before = self.src.read_bytes()
        backup_db.backup(self.src, self.dest, 14)
        self.assertEqual(self.src.read_bytes(), before)

    def test_keeps_only_the_newest_n(self):
        day = 86400
        base = time.mktime((2026, 1, 1, 12, 0, 0, 0, 0, -1))
        for i in range(20):
            backup_db.backup(self.src, self.dest, 14, now=base + i * day)
        names = sorted(p.name for p in self.dest.iterdir())
        self.assertEqual(len(names), 14)
        self.assertEqual(names[0], "dashboard-20260107.db")
        self.assertEqual(names[-1], "dashboard-20260120.db")

    def test_unrelated_files_in_the_folder_are_never_pruned(self):
        self.dest.mkdir()
        (self.dest / "notes.txt").write_text("keep me")
        for i in range(3):
            backup_db.backup(self.src, self.dest, 1, now=time.time() + i * 86400)
        self.assertTrue((self.dest / "notes.txt").exists())

    def test_backup_is_a_single_non_wal_file_even_when_the_source_is_wal(self):
        c = sqlite3.connect(self.src)
        c.execute("PRAGMA journal_mode=WAL")
        c.commit()
        c.close()
        out = backup_db.backup(self.src, self.dest, 14)
        r = sqlite3.connect(f"file:{out}?mode=ro", uri=True)
        self.assertEqual(r.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        r.execute("SELECT count(*) FROM tasks").fetchone()
        r.close()
        self.assertEqual([p.name for p in self.dest.iterdir()], [out.name])

    def test_same_day_rerun_replaces(self):
        backup_db.backup(self.src, self.dest, 14)
        c = sqlite3.connect(self.src)
        c.execute("INSERT INTO tasks (text) VALUES ('later')")
        c.commit()
        c.close()
        out = backup_db.backup(self.src, self.dest, 14)
        self.assertEqual(len(list(self.dest.iterdir())), 1)
        c = sqlite3.connect(out)
        self.assertEqual(c.execute("SELECT count(*) FROM tasks").fetchone()[0], 4)
        c.close()

    def test_missing_source_fails_and_creates_nothing_sound(self):
        with self.assertRaises(RuntimeError):
            backup_db.backup(self.root / "nope.db", self.dest, 14)

    def test_garbage_source_is_rejected_and_old_backups_survive(self):
        good = backup_db.backup(self.src, self.dest, 14, now=time.time() - 86400)
        self.src.write_bytes(b"this is not a database" * 100)
        with self.assertRaises((RuntimeError, sqlite3.Error)):
            backup_db.backup(self.src, self.dest, 14)
        self.assertTrue(good.exists())
        self.assertEqual([p.name for p in self.dest.iterdir() if p.name.startswith(".")], [])    # no temp left

    def test_empty_database_is_rejected(self):
        empty = self.root / "empty.db"
        sqlite3.connect(empty).close()
        with self.assertRaises(RuntimeError):
            backup_db.backup(empty, self.dest, 14)

    def test_script_exit_codes(self):
        env = {"PATH": os.environ["PATH"], "DASHBOARD_STATE_DIR": str(self.root)}
        r = subprocess.run([sys.executable, "-s", str(ROOT / "scripts" / "backup-db.py")], env=env, capture_output=True, text=True)
        self.assertEqual((r.returncode, "backup ok" in r.stdout), (0, True), r.stderr)
        r = subprocess.run([sys.executable, "-s", str(ROOT / "scripts" / "backup-db.py")], env={**env, "DASHBOARD_STATE_DIR": str(self.root / "none")},
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("FAILED", r.stderr)


class CtlTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.orig = (ctl.as_root, ctl.cmd_display, ctl.cmd_status)
        ctl.as_root = lambda argv: (self.calls.append(argv), 0)[1]
        ctl.cmd_display = lambda op: (self.calls.append(["display", op]), 0)[1]
        ctl.cmd_status = lambda: (self.calls.append(["status"]), 0)[1]

    def tearDown(self):
        ctl.as_root, ctl.cmd_display, ctl.cmd_status = self.orig

    def run_ctl(self, *args):
        self.calls.clear()
        return ctl.main(["dashboardctl", *args])

    def test_known_commands_map_to_fixed_actions(self):
        self.assertEqual(self.run_ctl("status"), 0)
        self.assertEqual(self.calls, [["status"]])
        self.run_ctl("restart")
        self.assertEqual(self.calls, [["systemctl", "restart", "dashboard-backend.service"]])
        self.run_ctl("kiosk", "start")
        self.assertEqual(self.calls, [["systemctl", "start", "dashboard-kiosk.service"]])
        self.run_ctl("kiosk", "stop")
        self.assertEqual(self.calls, [["loginctl", "terminate-user", "kiosk"]])
        self.run_ctl("display", "wake")
        self.assertEqual(self.calls, [["display", "wake"]])

    def test_logs_count_is_validated(self):
        self.run_ctl("logs")
        self.assertEqual(self.calls[0][-3:], ["-n", "50", "--no-pager"])
        for bad in ("0", "501", "-5", "10; reboot", "abc", "5 6"):
            self.assertEqual(self.run_ctl("logs", bad), 2, bad)
            self.assertEqual(self.calls, [], bad)

    def test_nothing_else_is_accepted(self):
        for args in (("shell",), ("display", "off"), ("display", "set_brightness"), ("kiosk",), ("kiosk", "restart"), ("restart", "now"),
                     ("status", "x"), ("--help",), (), ("display", "wake", "x"), ("logs", "5", "6")):
            self.assertEqual(self.run_ctl(*args), 2, args)
            self.assertEqual(self.calls, [], args)

    def test_helpers(self):
        self.assertEqual(ctl.human_age(5), "5 s")
        self.assertEqual(ctl.human_age(130), "2 min")
        self.assertEqual(ctl.human_age(7300), "2 h")
        self.assertEqual(ctl.human_age(200000), "2 d")
        self.assertEqual(ctl.human_age(-4), "0 s")
        v = ctl.parse_version("commit=abc123\ndirty=yes\ninstalled=2026-12-06 10:00:00\nsource=/home/x/personal-dashboard\njunk line\n")
        self.assertEqual((v["commit"], v["dirty"], v["source"]), ("abc123", "yes", "/home/x/personal-dashboard"))

    def test_status_runs_without_privileges_and_does_not_crash(self):
        ctl.cmd_status = self.orig[2]
        r = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "dashboardctl"), "status"], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("units (name, active", r.stdout)
        self.assertIn("health:", r.stdout)


class UnitFileTests(unittest.TestCase):
    def read(self, name):
        return (ROOT / "deploy" / "svc" / name).read_text()

    def test_backend_unit(self):
        u = self.read("dashboard-backend.service")
        for needle in ("User=dashboard", "MemoryMax=300M", "CPUQuota=25%", "NoNewPrivileges=yes", "ProtectSystem=strict", "ProtectHome=yes",
                       "StateDirectory=dashboard", "DASHBOARD_STATE_DIR=/var/lib/dashboard", "ExecStart=/usr/bin/python3 -s -m dashboard",
                       "RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX", "Restart=always"):
            self.assertIn(needle, u)
        directives = "\n".join(l for l in u.splitlines() if not l.lstrip().startswith("#"))
        self.assertNotIn("ProcSubset", directives)            # the host collector reads /proc/stat and /proc/meminfo
        self.assertNotRegex(u, r"(?m)^(After|Requires|Wants)=.*network")

    def test_no_unit_or_script_adds_passwordless_sudo(self):
        for p in list((ROOT / "deploy").rglob("*")) + [ROOT / "scripts" / "dashboardctl"]:
            if p.is_file():
                self.assertIsNone(re.search(r"NOPASSWD\s*:", p.read_text(errors="ignore")), p)

    def test_kiosk_and_timer(self):
        k = render.render(self.read("dashboard-kiosk.service"), {**EXAMPLE_HW, "KIOSK_VT": "4"})
        self.assertIn("systemctl start getty@tty4.service", k)
        self.assertIn("/opt/personal-dashboard/bin/kiosk-to-front", k)
        t = self.read("dashboard-backup.timer")
        self.assertIn("Persistent=true", t)
        self.assertIn("03:40", t)
        self.assertIn("IPAddressDeny=any", self.read("dashboard-backup.service"))

    def test_power_and_slice_files(self):
        self.assertEqual(re.findall(r"(?m)^(\w+)=(.*)$", self.read("50-dashboard-power.conf")),
                         [("HandlePowerKey", "ignore"), ("HandlePowerKeyLongPress", "poweroff")])
        s = render.render(self.read("kiosk-slice.conf"), EXAMPLE_HW)
        self.assertIn("MemoryMax=1200M", s)
        self.assertIn("MemoryHigh=1000M", s)

    def test_scripts_parse(self):
        for sh in ("install.sh", "deploy/svc/kiosk-to-front", "deploy/kiosk/kiosk-run", "deploy/kiosk/start-session",
                   "deploy/kiosk/labwc/autostart"):
            self.assertEqual(subprocess.run(["bash", "-n", str(ROOT / sh)]).returncode, 0, sh)
        for need in ("config/dashboard.toml", "config/sources.toml", "config/topics.toml", "frontend/index.html", "backend/dashboard/__main__.py"):
            self.assertTrue((ROOT / need).exists(), need)

    def test_installed_scripts_are_executable(self):
        for p in ("install.sh", "deploy/render.py", "scripts/backup-db.py", "scripts/dashboardctl", "deploy/svc/kiosk-to-front",
                  "deploy/kiosk/kiosk-run", "deploy/kiosk/start-session", "deploy/kiosk/labwc/autostart", "display/helper.py"):
            self.assertTrue(os.access(ROOT / p, os.X_OK), p)


class RenderTests(unittest.TestCase):
    """hardware.conf values end up in udev rules, unit files and XML run or parsed by root: they must be strict."""

    TEMPLATES = ("display/70-dashboard-display.rules", "display/dashboard-display.service", "kiosk/labwc/rc.xml",
                 "kiosk/labwc/environment", "kiosk/bash_profile", "svc/dashboard-kiosk.service", "svc/kiosk-slice.conf")

    def hw(self, **over):
        return {**EXAMPLE_HW, **over}

    def test_example_parses(self):
        self.assertEqual(EXAMPLE_HW["TRANSFORM"], "90")
        self.assertEqual(EXAMPLE_HW["TOUCH_DEVICE"], "")

    def test_every_template_renders_without_leftovers(self):
        for touch in ("", "ELAN Touchscreen (Finger)"):
            for drm in ("", "/dev/dri/card1"):
                v = self.hw(TOUCH_DEVICE=touch, DRM_DEVICE=drm)
                for t in self.TEMPLATES:
                    out = render.render((ROOT / "deploy" / t).read_text(), v)
                    self.assertNotRegex(out, r"@[A-Z_]+@|@IF:|@ENDIF@", t)

    def test_touch_block_only_with_a_touch_device(self):
        rule = (ROOT / "deploy" / "display" / "70-dashboard-display.rules").read_text()
        self.assertNotIn("dash-touch", render.render(rule, self.hw(TOUCH_DEVICE="")))
        out = render.render(rule, self.hw(TOUCH_DEVICE="ELAN Touchscreen (Finger)", BACKLIGHT="amdgpu_bl0"))
        self.assertIn('ATTRS{name}=="ELAN Touchscreen (Finger)"', out)
        self.assertIn('KERNEL=="amdgpu_bl0"', out)
        xml = render.render((ROOT / "deploy" / "kiosk" / "labwc" / "rc.xml").read_text(), self.hw(TOUCH_DEVICE="X Touch", OUTPUT="DSI-1"))
        self.assertIn('<touch deviceName="X Touch" mapToOutput="DSI-1"', xml)

    def test_unsafe_values_are_refused(self):
        for line in ('TOUCH_DEVICE="a\\"b"', 'TOUCH_DEVICE="x<y"', 'TOUCH_DEVICE="a&b"', "BACKLIGHT=..", "BACKLIGHT=../x",
                     "BACKLIGHT=a/b", "TRANSFORM=45", "KIOSK_VT=0", "KIOSK_VT=13", 'BROWSER="rm -rf /"', "BROWSER=a;b",
                     "DRM_DEVICE=/dev/sda", "KIOSK_MEMORY_MAX=1T", "UNKNOWN=1", "not a setting", 'OUTPUT="eDP-1'):
            with self.assertRaises(render.ConfigError, msg=line):
                render.parse(line + "\n")

    def test_comments_quotes_and_defaults(self):
        v = render.parse("# comment\n\nTOUCH_DEVICE='Some Touch'\nTRANSFORM=270\n")
        self.assertEqual((v["TOUCH_DEVICE"], v["TRANSFORM"], v["BACKLIGHT"]), ("Some Touch", "270", "intel_backlight"))

    def test_unknown_placeholder_or_unbalanced_block_is_an_error(self):
        for bad in ("@NOPE@\n", "# @IF:TOUCH_DEVICE@\nx\n", "x\n# @ENDIF@\n", "# @IF:NOPE@\nx\n# @ENDIF@\n"):
            with self.assertRaises(render.ConfigError, msg=bad):
                render.render(bad, EXAMPLE_HW)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as t:
            hw = Path(t) / "hw.conf"
            hw.write_text("BACKLIGHT=acpi_video0\n")
            out = Path(t) / "out"
            r = subprocess.run([sys.executable, "-I", str(ROOT / "deploy" / "render.py"), "render", str(hw),
                                str(ROOT / "deploy" / "svc" / "kiosk-slice.conf"), str(out)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("MemoryHigh=1000M", out.read_text())
            hw.write_text("BACKLIGHT=../x\n")
            r = subprocess.run([sys.executable, "-I", str(ROOT / "deploy" / "render.py"), "check", str(hw)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertIn("BACKLIGHT", r.stderr)

if __name__ == "__main__":
    unittest.main()
