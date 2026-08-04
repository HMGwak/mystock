"""index_daily <- layer1a's krx_index_daily (KOSPI/KOSDAQ composites only)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from mystock.l1b import attached_layer1a, l1b_write_transaction

_UPSERT_SQL = """
INSERT INTO index_daily (index_name, trade_date, close_price)
SELECT
    CASE idx_clss WHEN 'KOSPI' THEN 'KOSPI' ELSE 'KOSDAQ' END,
    substr(bas_dd, 1, 4) || '-' || substr(bas_dd, 5, 2) || '-' || substr(bas_dd, 7, 2),
    close_price
FROM l1a.krx_index_daily
WHERE idx_nm IN ('코스피', '코스닥') AND close_price IS NOT NULL
ON CONFLICT (index_name, trade_date) DO UPDATE SET close_price = excluded.close_price
"""


def derive_index_daily(
    l1b_conn: sqlite3.Connection, layer1a_path: Path | str, *, commit: bool = True
) -> int:
    with attached_layer1a(l1b_conn, layer1a_path):
        with l1b_write_transaction(l1b_conn, commit=commit):
            l1b_conn.execute("DELETE FROM index_daily")
            l1b_conn.execute(_UPSERT_SQL)
            return l1b_conn.execute("SELECT COUNT(*) FROM index_daily").fetchone()[0]
