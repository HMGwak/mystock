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

_A2_REQUIRED_COLUMNS = {
    "l1b_dart_fs_bs": {"source_rcept_no": 1},
    "l1b_dart_fs_is": {"source_rcept_no": 1, "net_income_parent": 0},
    "l1b_dart_fs_cf": {"source_rcept_no": 1},
    "l1b_dart_financial_provenance": {"payload_sha256": 1},
}
_A2_REMOVED_COLUMNS = {
    "l1b_dart_fs_bs": {"available_at", "has_later_correction"},
    "l1b_dart_fs_is": {"available_at", "has_later_correction", "eps_basic", "eps_diluted"},
    "l1b_dart_fs_cf": {"available_at", "has_later_correction"},
}
_A2_REQUIRED_FOREIGN_KEYS = {
    "l1b_dart_filing": {
        ("corp_code", "l1b_dart_fiscal_calendar", "corp_code"),
        ("bsns_year", "l1b_dart_fiscal_calendar", "bsns_year"),
    },
    "l1b_dart_fs_bs": {
        ("corp_code", "l1b_dart_fiscal_calendar", "corp_code"),
        ("bsns_year", "l1b_dart_fiscal_calendar", "bsns_year"),
    },
    "l1b_dart_fs_is": {
        ("corp_code", "l1b_dart_fiscal_calendar", "corp_code"),
        ("bsns_year", "l1b_dart_fiscal_calendar", "bsns_year"),
    },
    "l1b_dart_fs_cf": {
        ("corp_code", "l1b_dart_fiscal_calendar", "corp_code"),
        ("bsns_year", "l1b_dart_fiscal_calendar", "bsns_year"),
    },
    "l1b_dart_financial_provenance": {
        ("corp_code", "l1b_dart_fiscal_calendar", "corp_code"),
        ("bsns_year", "l1b_dart_fiscal_calendar", "bsns_year"),
    },
    "l1b_krx_market_cap_daily": {("stock_code", "l1b_dart_corp", "stock_code")},
}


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


def assert_layer1b_a2_schema(conn: sqlite3.Connection) -> None:
    """Fail before mutation when an old rebuildable L1b schema is open.

    L1b has no ALTER migrations by design.  ``CREATE TABLE IF NOT EXISTS``
    cannot change an existing table shape, so silently continuing would delete
    derived facts and then fail during an A2 insert.  The operator must select
    a fresh L1b path and rebuild it from immutable L1a data instead.
    """
    problems: list[str] = []
    for table, required in _A2_REQUIRED_COLUMNS.items():
        columns = {
            str(row["name"]): int(row["notnull"])
            for row in conn.execute(f"PRAGMA table_info({table})")
        }
        for name, notnull in required.items():
            if columns.get(name) != notnull:
                problems.append(f"{table}.{name}")
        for name in _A2_REMOVED_COLUMNS.get(table, set()):
            if name in columns:
                problems.append(f"{table}.{name} (obsolete)")
    for table, required in _A2_REQUIRED_FOREIGN_KEYS.items():
        present = {
            (str(row["from"]), str(row["table"]), str(row["to"]))
            for row in conn.execute(f"PRAGMA foreign_key_list({table})")
        }
        for foreign_key in required - present:
            problems.append(f"{table} foreign key {foreign_key!r}")
    if problems:
        raise RuntimeError(
            "layer1b schema is incompatible with A2; no rows were changed. "
            "Use a fresh L1b database path and rebuild it from L1a. "
            f"Mismatch: {', '.join(sorted(problems))}"
        )
