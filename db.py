"""Database connection, migration runner, and atomic transaction helpers."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from flask import current_app, g

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"

# In-process live-state change counter & condition variable for instant SSE wakeup.
_live_lock = threading.Lock()
_live_condition = threading.Condition(_live_lock)
_live_revision = 0


def utc_now() -> datetime:
    """Return timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    """Return ISO-8601 UTC timestamp string with second precision."""
    return utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


def notify_live_update() -> int:
    """Increment live state revision and wake up SSE listeners."""
    global _live_revision
    with _live_condition:
        _live_revision += 1
        _live_condition.notify_all()
        return _live_revision


def get_live_revision() -> int:
    """Read current live state revision."""
    with _live_lock:
        return _live_revision


def wait_for_live_update(last_seen_revision: int, timeout: float = 5.0) -> int:
    """Wait until live revision changes or timeout expires."""
    with _live_condition:
        if _live_revision == last_seen_revision:
            _live_condition.wait(timeout=timeout)
        return _live_revision


def open_connection(db_path: str) -> sqlite3.Connection:
    """Open a configured SQLite connection with WAL mode and foreign keys."""
    conn = sqlite3.connect(db_path, timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


def get_db() -> sqlite3.Connection:
    """Get request-scoped SQLite connection."""
    if "db" not in g:
        g.db = open_connection(current_app.config["DATABASE_PATH"])
    return g.db


def close_db(_exc: BaseException | None = None) -> None:
    """Close request-scoped SQLite connection."""
    db = g.pop("db", None)
    if db is not None:
        db.close()


@contextmanager
def immediate_transaction(db_path: str | None = None) -> Iterator[sqlite3.Connection]:
    """Execute work inside a SQLite BEGIN IMMEDIATE transaction for race-safe writes."""
    target_path = db_path or current_app.config["DATABASE_PATH"]
    conn = open_connection(target_path)
    try:
        conn.execute("BEGIN IMMEDIATE;")
        yield conn
        conn.execute("COMMIT;")
    except Exception:
        try:
            conn.execute("ROLLBACK;")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def apply_migrations(db_path: str) -> list[str]:
    """Apply all pending SQL migration scripts in lexical order."""
    applied_now: list[str] = []
    conn = open_connection(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL
            );
            """
        )
        rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
        already_applied = {r["version"] for r in rows}

        for sql_file in sorted(MIGRATIONS_DIR.glob("*.sql")):
            version = sql_file.stem
            if version in already_applied:
                continue
            script = sql_file.read_text(encoding="utf-8")
            conn.executescript(script)
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (version, utc_now_iso()),
            )
            applied_now.append(version)
    finally:
        conn.close()
    return applied_now
