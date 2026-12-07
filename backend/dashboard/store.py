"""SQLite store. One connection, WAL, small batched writes."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    name         TEXT PRIMARY KEY,
    payload      TEXT,
    updated_at   REAL,
    last_attempt REAL,
    last_error   TEXT,
    fail_count   INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS saved_papers (
    id       TEXT PRIMARY KEY,
    data     TEXT NOT NULL,
    saved_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    text    TEXT NOT NULL,
    done    INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL,
    done_at REAL
);
CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # --- source results -------------------------------------------------
    def save_success(self, name: str, payload: dict) -> None:
        now = time.time()
        with self._lock:
            self._db.execute(
                "INSERT INTO sources(name,payload,updated_at,last_attempt,last_error,fail_count)"
                " VALUES(?,?,?,?,NULL,0)"
                " ON CONFLICT(name) DO UPDATE SET payload=excluded.payload, updated_at=excluded.updated_at,"
                " last_attempt=excluded.last_attempt, last_error=NULL, fail_count=0",
                (name, json.dumps(payload, separators=(",", ":")), now, now),
            )

    def save_failure(self, name: str, error: str, fail_count: int) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO sources(name,last_attempt,last_error,fail_count) VALUES(?,?,?,?)"
                " ON CONFLICT(name) DO UPDATE SET last_attempt=excluded.last_attempt,"
                " last_error=excluded.last_error, fail_count=excluded.fail_count",
                (name, time.time(), error[:300], fail_count),
            )

    def load_source(self, name: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM sources WHERE name=?", (name,)).fetchone()
        if row is None:
            return None
        return {
            "payload": json.loads(row["payload"]) if row["payload"] else None,
            "updated_at": row["updated_at"],
            "last_attempt": row["last_attempt"],
            "last_error": row["last_error"],
            "fail_count": row["fail_count"],
        }

    # --- small settings -------------------------------------------------
    def get_setting(self, key: str, default=None):
        with self._lock:
            row = self._db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set_setting(self, key: str, value) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value)),
            )

    # --- saved papers ----------------------------------------------------
    def save_paper(self, paper: dict) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO saved_papers(id,data,saved_at) VALUES(?,?,?)",
                             (paper["id"], json.dumps(paper, separators=(",", ":")), time.time()))

    def unsave_paper(self, paper_id: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM saved_papers WHERE id=?", (paper_id,))

    def list_saved(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT data, saved_at FROM saved_papers ORDER BY saved_at DESC").fetchall()
        return [{**json.loads(r["data"]), "saved_at": r["saved_at"]} for r in rows]

    def saved_ids(self) -> list[str]:
        with self._lock:
            return [r["id"] for r in self._db.execute("SELECT id FROM saved_papers").fetchall()]

    # --- local tasks -----------------------------------------------------
    def add_task(self, text: str) -> None:
        with self._lock:
            self._db.execute("INSERT INTO tasks(text,created) VALUES(?,?)", (text, time.time()))

    def toggle_task(self, task_id: int) -> None:
        with self._lock:
            self._db.execute("UPDATE tasks SET done = 1-done, done_at = CASE WHEN done=0 THEN ? ELSE NULL END WHERE id=?",
                             (time.time(), task_id))

    def delete_task(self, task_id: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM tasks WHERE id=?", (task_id,))

    def list_tasks(self) -> list[dict]:
        with self._lock:
            self._db.execute("DELETE FROM tasks WHERE done=1 AND done_at < ?", (time.time() - 7 * 86400,))
            rows = self._db.execute("SELECT id,text,done,created FROM tasks ORDER BY done, created").fetchall()
        return [dict(r) for r in rows]

    def backup_to(self, dest: Path) -> None:
        """Consistent online copy (used by the nightly backup timer)."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            out = sqlite3.connect(str(dest))
            try:
                self._db.backup(out)
            finally:
                out.close()
