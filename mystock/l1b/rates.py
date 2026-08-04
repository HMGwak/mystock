"""rate_daily <- layer1a's krx_bond_daily (10Y/3Y benchmark KTB yields)."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from mystock.l1b import attached_layer1a, l1b_write_transaction

_ISU_MATURITY = re.compile(r"-(\d{2})(\d{2})\(")


def _maturity_year(isu_nm: str) -> int | None:
    match = _ISU_MATURITY.search(isu_nm)
    return None if match is None else 2000 + int(match.group(1))


def derive_rate_daily(
    l1b_conn: sqlite3.Connection, layer1a_path: Path | str, *, commit: bool = True
) -> int:
    with attached_layer1a(l1b_conn, layer1a_path):
        with l1b_write_transaction(l1b_conn, commit=commit):
            l1b_conn.execute("DELETE FROM rate_daily")
            rows = l1b_conn.execute(
                "SELECT bas_dd, isu_cd, isu_nm, close_yield "
                "FROM l1a.krx_bond_daily "
                "WHERE gov_bond_type = '지표' AND close_yield IS NOT NULL "
                "AND isu_nm LIKE '국고0%'"
            ).fetchall()
            out: list[tuple[str, str, float, str]] = []
            for bas_dd, isu_cd, isu_nm, close_yield in rows:
                maturity = _maturity_year(str(isu_nm))
                if maturity is None:
                    continue
                tenor = maturity - int(str(bas_dd)[:4])
                trade_date = f"{bas_dd[:4]}-{bas_dd[4:6]}-{bas_dd[6:8]}"
                if 9 <= tenor <= 10:
                    out.append(("KTB10Y", trade_date, float(close_yield) / 100, isu_cd))
                elif 3 <= tenor <= 4:
                    out.append(("KTB3Y", trade_date, float(close_yield) / 100, isu_cd))
            l1b_conn.executemany(
                "INSERT INTO rate_daily (rate_type, trade_date, yield, isu_cd) "
                "VALUES (?,?,?,?) "
                "ON CONFLICT (rate_type, trade_date) DO UPDATE SET "
                "yield = excluded.yield, isu_cd = excluded.isu_cd",
                out,
            )
            return len(out)
