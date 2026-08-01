"""SQLite connections and schema application.

Layer 1a needs no migration machinery: the database is rebuildable from
``data/l1_raw/`` at any time, so changing the schema means deleting the file
and reloading. ``apply_schema`` just runs a ``CREATE TABLE IF NOT EXISTS``
script, which is idempotent.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_DIR = Path(__file__).resolve().parent

# WAL survives reader/writer overlap; foreign_keys is off by default in SQLite.
_PRAGMAS = (
    "PRAGMA journal_mode=WAL",
    "PRAGMA foreign_keys=ON",
    "PRAGMA busy_timeout=5000",
    "PRAGMA synchronous=NORMAL",
)


def connect(db_path: Path | str) -> sqlite3.Connection:
    """Open (creating parent dirs) and configure a SQLite connection."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    for pragma in _PRAGMAS:
        conn.execute(pragma)
    return conn


def apply_schema(conn: sqlite3.Connection, schema_name: str = "layer1a.sql") -> None:
    """Run a schema script. Idempotent - every statement is IF NOT EXISTS."""
    sql = (SCHEMA_DIR / schema_name).read_text(encoding="utf-8")
    with conn:
        conn.executescript(sql)


def open_layer1a(db_path: Path | str) -> sqlite3.Connection:
    """Connect to layer1a.db with its schema applied."""
    conn = connect(db_path)
    apply_schema(conn, "layer1a.sql")
    return conn


def open_layer1b(db_path: Path | str) -> sqlite3.Connection:
    """Connect to layer1b.db with its schema applied."""
    conn = connect(db_path)
    apply_schema(conn, "layer1b.sql")
    return conn
