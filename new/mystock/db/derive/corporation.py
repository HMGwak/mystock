"""l1b_dart_corp <- layer1a's dart_corp + dart_company.

Keeps only companies whose (trimmed) stock_code is on the KRX board as of
the most recent trading day in layer1a - that is "listed, common stock" for
dart_corp's ~118k rows, most of which are unlisted subsidiaries and funds.

fiscal_month and induty_code both come from dart_company, which accumulates
a new row every fetch (see layer1a.sql); both are read off the SAME latest
row per corp_code (MAX(fetch_id)) so they can never describe two different
points in time.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from mystock.db.derive import attached_layer1a, l1b_write_transaction

_CURRENT_ROSTER_SQL = """
SELECT
    dc.corp_code,
    trim(dc.stock_code),
    dc.corp_name,
    latest.corp_cls,
    CAST(latest.acc_mt AS INTEGER),
    latest.induty_code
FROM l1a.dart_corp dc
JOIN (
    SELECT corp_code, corp_cls, acc_mt, induty_code
    FROM l1a.dart_company c
    WHERE fetch_id = (
        SELECT MAX(fetch_id) FROM l1a.dart_company c2 WHERE c2.corp_code = c.corp_code
    )
) latest ON latest.corp_code = dc.corp_code
JOIN (
    SELECT DISTINCT isu_cd
    FROM l1a.krx_daily_quote
    WHERE bas_dd = (SELECT MAX(bas_dd) FROM l1a.krx_daily_quote)
) listed ON listed.isu_cd = trim(dc.stock_code)
WHERE trim(dc.stock_code) <> ''
"""

_DELETE_STALE_SQL = f"""
DELETE FROM l1b_dart_corp
WHERE NOT EXISTS (
    SELECT 1
    FROM ({_CURRENT_ROSTER_SQL}) AS current_roster
    WHERE current_roster.corp_code = l1b_dart_corp.corp_code
)
"""

_UPSERT_SQL = f"""
INSERT INTO l1b_dart_corp (
    corp_code, stock_code, corp_name, corp_cls, fiscal_month, induty_code
)
{_CURRENT_ROSTER_SQL}
ON CONFLICT (corp_code) DO UPDATE SET
    stock_code   = excluded.stock_code,
    corp_name    = excluded.corp_name,
    corp_cls     = excluded.corp_cls,
    fiscal_month = excluded.fiscal_month,
    induty_code  = excluded.induty_code
"""


def derive_corporation(
    l1b_conn: sqlite3.Connection, layer1a_db_path: Path | str, *, commit: bool = True
) -> int:
    """Rebuild the exact latest-KRX current-company roster from L1a.

    Removing a company that left the latest KRX day is part of the rebuild,
    not an optional cleanup.  Its market-cap children cascade away; a full
    L1b build derives market cap again immediately after this step.
    """
    with (
        attached_layer1a(l1b_conn, layer1a_db_path),
        l1b_write_transaction(l1b_conn, commit=commit),
    ):
        l1b_conn.execute(_DELETE_STALE_SQL)
        l1b_conn.execute(_UPSERT_SQL)
        return l1b_conn.execute("SELECT changes()").fetchone()[0]
