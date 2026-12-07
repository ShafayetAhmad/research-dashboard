#!/usr/bin/python3 -s
"""Nightly copy of the dashboard database. Run by dashboard-backup.service as user `dashboard`.

Uses SQLite's online backup API, so it is safe while the backend has the database open (WAL).
A copy is only kept if PRAGMA integrity_check says "ok". Keeps the newest N daily copies.
Copies live on the same disk as the data: they protect against corruption and mistakes, not against losing the disk.
"""
from __future__ import annotations

import os
import re
import sqlite3
import sys
import time
from pathlib import Path

STATE = Path(os.environ.get("DASHBOARD_STATE_DIR", "/var/lib/dashboard"))
SRC = STATE / "dashboard.db"
DEST = STATE / "backups"
KEEP = 14
NAME = re.compile(r"^dashboard-(\d{8})\.db$")


def backup(src: Path = SRC, dest: Path = DEST, keep: int = KEEP, now: float | None = None) -> Path:
    """Write dashboard-YYYYMMDD.db into dest and prune old ones. Raises RuntimeError if the copy is not sound."""
    if not src.is_file():
        raise RuntimeError(f"database not found: {src}")
    os.umask(0o077)
    dest.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d", time.localtime(now))
    final = dest / f"dashboard-{stamp}.db"
    tmp = dest / f".dashboard-{stamp}.tmp"
    tmp.unlink(missing_ok=True)
    s = d = None
    try:
        s = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30)
        d = sqlite3.connect(tmp)
        s.backup(d)
        d.commit()
        d.execute("PRAGMA journal_mode=DELETE")   # the source is WAL; a backup must be one self-contained file, no -wal/-shm
        result = d.execute("PRAGMA integrity_check").fetchone()
        tables = d.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
        if result != ("ok",) or tables == 0:
            raise RuntimeError(f"backup rejected: integrity_check={result!r} tables={tables}")
    except BaseException:
        for c in (d, s):
            if c is not None:
                c.close()
        d = s = None
        tmp.unlink(missing_ok=True)          # never leave a half-written copy behind
        raise
    finally:
        for c in (d, s):
            if c is not None:
                c.close()
    os.replace(tmp, final)
    for old in sorted(p for p in dest.iterdir() if NAME.match(p.name))[:-keep]:
        old.unlink()
    return final


def main() -> int:
    try:
        out = backup()
    except (RuntimeError, sqlite3.Error, OSError) as exc:
        print(f"backup FAILED: {exc}", file=sys.stderr)
        return 1
    print(f"backup ok: {out.name} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
