"""Load KRX responses into layer1a.db.

One call becomes one ``fetch`` row plus one ``krx_daily_quote`` row per issue.
Nothing is interpreted: every one of the 15 fields is written as the string the
API returned, under its own (lowercased) vendor name. A field the API omits
becomes NULL; a field it sends as ``""`` stays ``""`` - those are different
facts and Layer 1a keeps them apart.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path

from mystock.db.ingestion.krx.client import FIELDS, Market, Row

# Vendor field -> column. Lowercasing is the whole transformation.
COLUMNS: tuple[str, ...] = tuple(field.lower() for field in FIELDS)

_FETCH_INSERT = """
INSERT INTO fetch (source, endpoint, params_json, fetched_at, http_status, row_count, raw_file)
VALUES (?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (source, endpoint, params_json)
    WHERE NOT (source = 'dart' AND endpoint = 'fnlttSinglAcntAll.json')
    DO UPDATE SET
    fetched_at  = excluded.fetched_at,
    http_status = excluded.http_status,
    row_count   = excluded.row_count,
    raw_file    = excluded.raw_file
RETURNING id
"""

_QUOTE_INSERT = f"""
INSERT INTO krx_daily_quote (fetch_id, {", ".join(COLUMNS)})
VALUES ({", ".join("?" * (len(COLUMNS) + 1))})
ON CONFLICT (bas_dd, isu_cd) DO UPDATE SET
    fetch_id = excluded.fetch_id,
    {", ".join(f"{c} = excluded.{c}" for c in COLUMNS if c not in ("bas_dd", "isu_cd"))}
"""


def params_json(params: dict[str, str]) -> str:
    """Canonical parameter text - sorted keys, so the UNIQUE key is stable.

    This is the resume key: callers compare it against ``already_loaded``.
    """
    return json.dumps(params, sort_keys=True, separators=(",", ":"))


def record_fetch(
    conn: sqlite3.Connection,
    *,
    source: str,
    endpoint: str,
    params: dict[str, str],
    row_count: int,
    fetched_at: str | None = None,
    http_status: int | None = None,
    raw_file: str | None = None,
) -> int:
    """Upsert the fetch row and return its id."""
    stamp = fetched_at or datetime.now(UTC).isoformat(timespec="milliseconds")
    row = conn.execute(
        _FETCH_INSERT,
        (source, endpoint, params_json(params), stamp, http_status, row_count, raw_file),
    ).fetchone()
    return int(row[0])


def load_rows(
    conn: sqlite3.Connection,
    fetch_id: int,
    rows: list[Row],
) -> int:
    """Write quote rows for one market-day. Returns the number written."""
    if not rows:
        return 0
    payload = [
        (fetch_id, *(row.get(field) for field in FIELDS))
        for row in rows
    ]
    conn.executemany(_QUOTE_INSERT, payload)
    return len(payload)


def load_day(
    conn: sqlite3.Connection,
    *,
    market: Market,
    bas_dd: date,
    endpoint: str,
    params: dict[str, str],
    rows: list[Row],
    fetched_at: str | None = None,
    http_status: int | None = None,
    raw_file: Path | str | None = None,
) -> tuple[int, int]:
    """Load one market-day in a single transaction.

    Returns ``(fetch_id, rows_written)``. An empty ``rows`` list still records
    the fetch - that is how a non-trading day is remembered and skipped on the
    next run.
    """
    del market, bas_dd  # identity lives in params/rows; kept for call-site clarity
    with conn:
        fetch_id = record_fetch(
            conn,
            source="krx",
            endpoint=endpoint,
            params=params,
            row_count=len(rows),
            fetched_at=fetched_at,
            http_status=http_status,
            raw_file=str(raw_file) if raw_file is not None else None,
        )
        written = load_rows(conn, fetch_id, rows)
    return fetch_id, written


def already_loaded(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    """(endpoint, params_json) pairs already in ``fetch`` - the resume cache."""
    return {
        (row["endpoint"], row["params_json"])
        for row in conn.execute(
            "SELECT endpoint, params_json FROM fetch WHERE source = 'krx'"
        )
    }
