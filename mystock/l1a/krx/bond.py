"""Load KRX bond-yield responses (bon/kts_bydd_trd, 국채전문유통시장) into layer1a.db.

One call becomes one ``fetch`` row plus one ``krx_bond_daily`` row per issue
returned - every row the API sends is stored, not just the benchmark
maturities. ``krx_bond_daily`` is a typed projection of the 17 response
fields: the identity fields (bas_dd, isu_cd, isu_nm) and the bond type stay
verbatim text, while CLSPRC/CLSPRC_YD are interpreted exactly once -
thousands separators stripped, stored as REAL - because that is what
downstream consumers query. A field the API leaves "" is NULL, never zero.
The full verbatim response is preserved in the raw
``BOND_KTS_<yyyymmdd>.json.gz`` files (same gzip+json format as raw.py),
from which this table can be rebuilt at any time.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

from mystock.l1a.krx.client import Row
from mystock.l1a.krx.load import record_fetch

# Column order of the typed projection, fetch_id aside.
COLUMNS: tuple[str, ...] = (
    "bas_dd",
    "isu_cd",
    "isu_nm",
    "gov_bond_type",
    "close_price",
    "close_yield",
)

_BOND_INSERT = """
INSERT INTO krx_bond_daily
    (fetch_id, bas_dd, isu_cd, isu_nm, gov_bond_type, close_price, close_yield)
VALUES (?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (bas_dd, isu_cd) DO UPDATE SET
    fetch_id = excluded.fetch_id,
    isu_nm = excluded.isu_nm,
    gov_bond_type = excluded.gov_bond_type,
    close_price = excluded.close_price,
    close_yield = excluded.close_yield
"""


def raw_path(krx_raw_dir: Path, bas_dd: date) -> Path:
    """Path rule: <krx_raw_dir>/BOND_KTS_<yyyymmdd>.json.gz.

    Distinct from the quote files (<MARKET>_<yyyymmdd>.json.gz) and the index
    files (IDX_<INDEX>_<yyyymmdd>.json.gz) so one directory holds all families
    without a name collision. Read/write them with ``raw.write``/
    ``raw.read_rows`` - the format is identical.
    """
    return Path(krx_raw_dir) / f"BOND_KTS_{bas_dd:%Y%m%d}.json.gz"


def _real(text: str | None) -> float | None:
    """The one sanctioned interpretation: "10,077.80" -> 10077.80, "" -> NULL."""
    if text is None or text == "":
        return None
    return float(text.replace(",", ""))


def load_bond_rows(
    conn: sqlite3.Connection,
    fetch_id: int,
    rows: list[Row],
) -> int:
    """Write bond rows for one market-day. Returns the number written."""
    if not rows:
        return 0
    payload = [
        (
            fetch_id,
            row.get("BAS_DD"),
            row.get("ISU_CD"),
            row.get("ISU_NM"),
            row.get("GOVBND_ISU_TP_NM"),
            _real(row.get("CLSPRC")),
            _real(row.get("CLSPRC_YD")),
        )
        for row in rows
    ]
    conn.executemany(_BOND_INSERT, payload)
    return len(payload)


def load_bond_day(
    conn: sqlite3.Connection,
    *,
    bas_dd: date,
    endpoint: str,
    params: dict[str, str],
    rows: list[Row],
    fetched_at: str | None = None,
    http_status: int | None = None,
    raw_file: Path | str | None = None,
) -> tuple[int, int]:
    """Load one bond-market day in a single transaction.

    Returns ``(fetch_id, rows_written)``. An empty ``rows`` list still records
    the fetch - that is how a non-trading day is remembered and skipped on the
    next run.
    """
    del bas_dd  # identity lives in params/rows; kept for call-site clarity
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
        written = load_bond_rows(conn, fetch_id, rows)
    return fetch_id, written


def verify_bond_day(
    conn: sqlite3.Connection, bas_dd: date, rows: list[Row]
) -> list[str]:
    """Compare the rows just fetched/read against what is now in the DB for
    this exact market-day. Meant to run right after load_bond_day, in the same
    call - not as a separate offline pass over already-trusted data. Returns
    mismatch descriptions; empty means lossless.

    The comparison is keyed by this fetch's own isu_cd values: every fetched
    issue must be stored with matching values.
    """
    keys = {row["ISU_CD"] for row in rows}
    db_rows = {
        row["isu_cd"]: row
        for row in conn.execute(
            "SELECT isu_cd, close_price, close_yield"
            " FROM krx_bond_daily WHERE bas_dd = ?",
            (f"{bas_dd:%Y%m%d}",),
        )
        if row["isu_cd"] in keys
    }
    problems: list[str] = []
    for record in rows:
        isu = record["ISU_CD"]
        db_row = db_rows.get(isu)
        if db_row is None:
            problems.append(f"BOND {bas_dd}: {isu} missing from db")
            continue
        for field, column in (("CLSPRC", "close_price"), ("CLSPRC_YD", "close_yield")):
            if _real(record.get(field)) != db_row[column]:
                problems.append(
                    f"BOND {bas_dd}: {isu}:{field}"
                    f" fetched={record.get(field)!r} db={db_row[column]!r}"
                )
    return problems
