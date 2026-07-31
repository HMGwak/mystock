"""SQLite connection helpers (stdlib sqlite3 only).

Single-writer discipline: the app opens exactly one connection with write
access per process. WAL mode lets readers proceed while that writer works;
``busy_timeout`` makes a contending writer wait instead of failing fast.
"""

import sqlite3
from pathlib import Path

JOURNAL_MODE = "WAL"
BUSY_TIMEOUT_MS = 5000


def connect(db_path: Path | str) -> sqlite3.Connection:
    """Open (creating if needed) the database with the app's standard pragmas.

    - journal_mode=WAL: concurrent readers during the single writer's work.
    - foreign_keys=ON: enforce REFERENCES clauses (SQLite default is OFF).
    - busy_timeout=5000ms: wait for locks instead of raising SQLITE_BUSY.
    """
    path = Path(db_path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA journal_mode={JOURNAL_MODE}")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    return conn


def database_file(conn: sqlite3.Connection) -> Path | None:
    """Return the on-disk path of the connection's main database, or None for in-memory DBs."""
    for _, name, file in conn.execute("PRAGMA database_list"):
        if name == "main":
            return Path(file) if file else None
    return None


def backup(conn: sqlite3.Connection, dest_path: Path | str) -> Path:
    """Copy the database to dest_path using sqlite3's online backup API.

    Safe to run while the source connection holds a WAL write snapshot; the
    backup is a consistent point-in-time copy.
    """
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(dest) as target:
        conn.backup(target)
    return dest
