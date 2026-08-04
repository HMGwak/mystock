"""dividend <- layer1a's dart_dividend (alotMatter rows, per-share facts only)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from mystock.l1b import attached_layer1a, l1b_write_transaction

_UPSERT_SQL = """
INSERT INTO dividend (corp_code, period_end, stock_kind, dps, dividend_yield)
SELECT
    corp_code,
    MAX(stlm_dt),
    stock_knd,
    CAST(REPLACE(MAX(CASE WHEN se = '주당 현금배당금(원)' THEN thstrm END), ',', '') AS REAL),
    CAST(REPLACE(MAX(CASE WHEN se = '현금배당수익률(%)' THEN thstrm END), ',', '') AS REAL)
FROM l1a.dart_dividend
WHERE stock_knd IN ('보통주', '우선주')
  AND se IN ('주당 현금배당금(원)', '현금배당수익률(%)')
GROUP BY corp_code, bsns_year, stock_knd
ON CONFLICT (corp_code, period_end, stock_kind) DO UPDATE SET
    dps = excluded.dps,
    dividend_yield = excluded.dividend_yield
"""


def derive_dividend(
    l1b_conn: sqlite3.Connection, layer1a_path: Path | str, *, commit: bool = True
) -> int:
    with attached_layer1a(l1b_conn, layer1a_path):
        with l1b_write_transaction(l1b_conn, commit=commit):
            l1b_conn.execute("DELETE FROM dividend")
            l1b_conn.execute(_UPSERT_SQL)
            return l1b_conn.execute("SELECT COUNT(*) FROM dividend").fetchone()[0]
