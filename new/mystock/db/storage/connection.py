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

_L2A_REQUIRED_COLUMNS = {
    "l2_compute_run": {
        "run_id",
        "layer",
        "status",
        "formula_registry_version",
        "l1b_schema_fingerprint",
        "selected_input_fingerprint",
        "selected_input_row_count",
        "indicator_row_count",
        "blocked_row_count",
        "started_at",
        "finished_at",
        "error_code",
        "error_message",
        "metadata_json",
    },
    "l2_indicator_value": {
        "run_id",
        "corp_code",
        "bsns_year",
        "reprt_code",
        "indicator_code",
        "basis",
        "value_text",
        "status",
        "reason_code",
        "input_refs_json",
        "input_fingerprint",
        "provenance_json",
    },
    "l2_blocked_report": {
        "run_id",
        "corp_code",
        "bsns_year",
        "reprt_code",
        "indicator_code",
        "eligibility",
        "reason_code",
        "evidence_json",
        "input_refs_json",
        "input_fingerprint",
    },
}
_L2A_REQUIRED_INDEXES = {"ix_l2_indicator_lookup", "ix_l2_blocked_lookup"}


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


def open_layer2a(db_path: Path | str) -> sqlite3.Connection:
    """Connect to the append-only Layer 2a result database."""
    path = Path(db_path)
    if path.exists() and path.stat().st_size:
        probe = sqlite3.connect(path)
        try:
            existing = {
                str(row[0])
                for row in probe.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if existing & set(_L2A_REQUIRED_COLUMNS):
                assert_layer2a_schema(probe)
        finally:
            probe.close()
    conn = connect(db_path)
    apply_schema(conn, "layer2a.sql")
    assert_layer2a_schema(conn)
    return conn


def assert_layer2a_schema(conn: sqlite3.Connection) -> None:
    """Reject partial/obsolete L2a databases; no ALTER migration is attempted."""
    problems: list[str] = []
    for table, required in _L2A_REQUIRED_COLUMNS.items():
        columns = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
        if not columns:
            problems.append(f"{table} missing")
        elif required - columns:
            problems.append(f"{table} columns {sorted(required - columns)}")
    run_pk = [row[1] for row in conn.execute("PRAGMA table_info(l2_compute_run)") if row[5]]
    if run_pk != ["run_id"]:
        problems.append("l2_compute_run primary key")
    for table, expected in {
        "l2_indicator_value": [
            "run_id",
            "corp_code",
            "bsns_year",
            "reprt_code",
            "indicator_code",
            "basis",
        ],
        "l2_blocked_report": ["run_id", "corp_code", "bsns_year", "reprt_code", "indicator_code"],
    }.items():
        primary_key = [
            row[1]
            for row in sorted(conn.execute(f"PRAGMA table_info({table})"), key=lambda item: item[5])
            if row[5]
        ]
        if primary_key != expected:
            problems.append(f"{table} primary key")
    indexes = {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'"
        )
    }
    for index in _L2A_REQUIRED_INDEXES - indexes:
        problems.append(f"missing index {index}")
    for table in ("l2_indicator_value", "l2_blocked_report"):
        foreign_keys = {
            (row[3], row[2], row[4]) for row in conn.execute(f"PRAGMA foreign_key_list({table})")
        }
        if ("run_id", "l2_compute_run", "run_id") not in foreign_keys:
            problems.append(f"{table} run_id foreign key")
    if problems:
        raise RuntimeError(
            "layer2a schema is incompatible; use a fresh database path. " + "; ".join(problems)
        )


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
