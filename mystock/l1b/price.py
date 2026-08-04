"""price_daily <- layer1a's krx_daily_quote.

Casts the seven numeric fields to INTEGER, drops the three derivable ones
(mktcap, cmpprevdd_prc, fluc_rt - see layer1b.sql), and keeps only issues
whose isu_cd matches a trimmed dart_corp.stock_code, which is what excludes
preferred stock (see PLAN-L1B.md).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from mystock.l1b import attached_layer1a, l1b_write_transaction

_UPSERT_SQL = """
INSERT INTO price_daily (
    stock_code, trade_date, isu_nm, mkt_nm, sect_tp_nm,
    close_price, open_price, high_price, low_price,
    volume, trading_value, listed_shares
)
SELECT
    q.isu_cd,
    substr(q.bas_dd, 1, 4) || '-' || substr(q.bas_dd, 5, 2) || '-' || substr(q.bas_dd, 7, 2),
    q.isu_nm,
    q.mkt_nm,
    q.sect_tp_nm,
    CAST(q.tdd_clsprc AS INTEGER),
    CAST(q.tdd_opnprc AS INTEGER),
    CAST(q.tdd_hgprc AS INTEGER),
    CAST(q.tdd_lwprc AS INTEGER),
    CAST(q.acc_trdvol AS INTEGER),
    CAST(q.acc_trdval AS INTEGER),
    CAST(q.list_shrs AS INTEGER)
FROM l1a.krx_daily_quote q
JOIN (
    SELECT DISTINCT trim(stock_code) AS stock_code
    FROM l1a.dart_corp
    WHERE trim(stock_code) <> ''
) listed ON listed.stock_code = q.isu_cd
WHERE q.bas_dd >= ?
ON CONFLICT (stock_code, trade_date) DO UPDATE SET
    isu_nm        = excluded.isu_nm,
    mkt_nm        = excluded.mkt_nm,
    sect_tp_nm    = excluded.sect_tp_nm,
    close_price   = excluded.close_price,
    open_price    = excluded.open_price,
    high_price    = excluded.high_price,
    low_price     = excluded.low_price,
    volume        = excluded.volume,
    trading_value = excluded.trading_value,
    listed_shares = excluded.listed_shares
"""


def derive_price(
    l1b_conn: sqlite3.Connection,
    layer1a_db_path: Path | str,
    *,
    commit: bool = True,
    full: bool = False,
) -> int:
    """Rebuild price_daily from layer1a.db. Idempotent - rerunning
    overwrites each (stock_code, trade_date) with the same values. Returns
    the number of rows inserted or updated."""
    watermark = ""
    if not full:
        row = l1b_conn.execute("SELECT MAX(trade_date) FROM price_daily").fetchone()
        if row[0]:
            watermark = row[0].replace("-", "")
    with (
        attached_layer1a(l1b_conn, layer1a_db_path),
        l1b_write_transaction(l1b_conn, commit=commit),
    ):
        l1b_conn.execute(_UPSERT_SQL, (watermark,))
        return l1b_conn.execute("SELECT changes()").fetchone()[0]
