"""Load KRX index responses (idx/kospi_dd_trd, idx/kosdaq_dd_trd) into layer1a.db.

One call becomes one ``fetch`` row plus one ``krx_index_daily`` row per index
returned - every row the API sends is stored, not just the 코스피/코스닥
composites. ``krx_index_daily`` is a typed projection of the 12 response
fields: the identity fields (bas_dd, idx_clss, idx_nm) stay verbatim text,
while CLSPRC_IDX/FLUC_RT are interpreted exactly once - thousands separators
stripped, stored as REAL - because that is what downstream consumers query.
An index the API leaves "" (header rows like "코스피 (외국주포함)") is NULL,
never zero. The full verbatim response is preserved in the raw
``IDX_<INDEX>_<yyyymmdd>.json.gz`` files (same gzip+json format as raw.py),
from which this table can be rebuilt at any time.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

from mystock.l1a.krx.client import Market, Row
from mystock.l1a.krx.load import record_fetch

# Column order of the typed projection, fetch_id aside.
COLUMNS: tuple[str, ...] = ("bas_dd", "idx_clss", "idx_nm", "close_price", "fluctuation_rate")

_INDEX_INSERT = """
INSERT INTO krx_index_daily (fetch_id, bas_dd, idx_clss, idx_nm, close_price, fluctuation_rate)
VALUES (?, ?, ?, ?, ?, ?)
ON CONFLICT (bas_dd, idx_clss, idx_nm) DO UPDATE SET
    fetch_id = excluded.fetch_id,
    close_price = excluded.close_price,
    fluctuation_rate = excluded.fluctuation_rate
"""


def raw_path(krx_raw_dir: Path, index: Market, bas_dd: date) -> Path:
    """Path rule: <krx_raw_dir>/IDX_<INDEX>_<yyyymmdd>.json.gz.

    Distinct from the quote files (<MARKET>_<yyyymmdd>.json.gz) so one
    directory holds both families without a name collision. Read/write them
    with ``raw.write``/``raw.read_rows`` - the format is identical.
    """
    return Path(krx_raw_dir) / f"IDX_{index}_{bas_dd:%Y%m%d}.json.gz"


def _real(text: str | None) -> float | None:
    """The one sanctioned interpretation: "1,046.81" -> 1046.81, "" -> NULL."""
    if text is None or text == "":
        return None
    return float(text.replace(",", ""))


def load_index_rows(
    conn: sqlite3.Connection,
    fetch_id: int,
    rows: list[Row],
) -> int:
    """Write index rows for one index-family-day. Returns the number written."""
    if not rows:
        return 0
    payload = [
        (
            fetch_id,
            row.get("BAS_DD"),
            row.get("IDX_CLSS"),
            row.get("IDX_NM"),
            _real(row.get("CLSPRC_IDX")),
            _real(row.get("FLUC_RT")),
        )
        for row in rows
    ]
    conn.executemany(_INDEX_INSERT, payload)
    return len(payload)


def load_index_day(
    conn: sqlite3.Connection,
    *,
    index: Market,
    bas_dd: date,
    endpoint: str,
    params: dict[str, str],
    rows: list[Row],
    fetched_at: str | None = None,
    http_status: int | None = None,
    raw_file: Path | str | None = None,
) -> tuple[int, int]:
    """Load one index-family-day in a single transaction.

    Returns ``(fetch_id, rows_written)``. An empty ``rows`` list still records
    the fetch - that is how a non-trading day is remembered and skipped on the
    next run.
    """
    del index, bas_dd  # identity lives in params/rows; kept for call-site clarity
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
        written = load_index_rows(conn, fetch_id, rows)
    return fetch_id, written


def verify_index_day(
    conn: sqlite3.Connection, index: Market, bas_dd: date, rows: list[Row]
) -> list[str]:
    """Compare the rows just fetched/read against what is now in the DB for
    this exact index-day. Meant to run right after load_index_day, in the same
    call - not as a separate offline pass over already-trusted data. Returns
    mismatch descriptions; empty means lossless.

    Both index families share bas_dd and this table has no market column, so
    the comparison is keyed by this fetch's own (idx_clss, idx_nm) pairs:
    every fetched key must be stored with matching values. Rows written by
    the other family's call for the same day are neither expected nor flagged.
    """
    keys = {(row["IDX_CLSS"], row["IDX_NM"]) for row in rows}
    db_rows = {
        (row["idx_clss"], row["idx_nm"]): row
        for row in conn.execute(
            "SELECT idx_clss, idx_nm, close_price, fluctuation_rate"
            " FROM krx_index_daily WHERE bas_dd = ?",
            (f"{bas_dd:%Y%m%d}",),
        )
        if (row["idx_clss"], row["idx_nm"]) in keys
    }
    problems: list[str] = []
    for record in rows:
        key = (record["IDX_CLSS"], record["IDX_NM"])
        db_row = db_rows.get(key)
        if db_row is None:
            problems.append(f"{index} {bas_dd}: {record['IDX_NM']} missing from db")
            continue
        for field, column in (("CLSPRC_IDX", "close_price"), ("FLUC_RT", "fluctuation_rate")):
            if _real(record.get(field)) != db_row[column]:
                problems.append(
                    f"{index} {bas_dd}: {record['IDX_NM']}:{field}"
                    f" fetched={record.get(field)!r} db={db_row[column]!r}"
                )
    return problems
