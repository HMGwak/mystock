"""Derive company total market capitalization from L1a KRX issue quotes.

``price_daily`` remains a common-share price table.  This module
separately preserves the common issue plus every prefix-linked preferred issue
so valuation inputs never silently omit preferred capitalization.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from mystock.l1b import attached_layer1a, l1b_write_transaction


def _market_cap(value: object, *, isu_cd: str, trade_date: str) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        raise ValueError(
            f"invalid KRX market cap for isu_cd={isu_cd!r}, trade_date={trade_date!r}: {value!r}"
        ) from None


def _validate_latest_link_contract(conn: sqlite3.Connection) -> None:
    """Validate §1.6.1 against the latest KRX trading day only.

    ``corp`` is itself a latest-trading-day common-share roster.
    Historical KRX quotes include delisted issues, so applying this contract
    to every date would reject valid rebuilds for facts that are intentionally
    outside the current company roster.
    """
    common = [
        str(row["stock_code"])
        for row in conn.execute("SELECT stock_code FROM corp ORDER BY stock_code")
    ]
    if any(len(code) != 6 or not code.endswith("0") for code in common):
        raise RuntimeError(
            "stock-code link contract: a DART-matched common code does not end in '0'"
        )
    prefixes = [code[:5] for code in common]
    if len(prefixes) != len(set(prefixes)):
        raise RuntimeError("stock-code link contract: duplicate common-stock five-digit prefix")
    common_set = set(common)
    latest_day = conn.execute("SELECT MAX(bas_dd) FROM l1a.krx_daily_quote").fetchone()[0]
    if latest_day is None:
        return
    issues = {
        str(row["isu_cd"])
        for row in conn.execute(
            "SELECT DISTINCT isu_cd FROM l1a.krx_daily_quote WHERE bas_dd = ?", (latest_day,)
        )
    }
    preferred = sorted(issues - common_set)
    orphans = [code for code in preferred if len(code) != 6 or code[:5] not in set(prefixes)]
    if orphans:
        raise RuntimeError(
            "stock-code link contract: unmatched KRX issue has no common-stock prefix: "
            f"{orphans[:10]!r}"
        )


def derive_market_cap(
    l1b_conn: sqlite3.Connection,
    layer1a_db_path: Path | str,
    *,
    commit: bool = True,
    full: bool = False,
) -> int:
    """Rebuild ``market_cap_daily`` and enforce the link contract."""
    with (
        attached_layer1a(l1b_conn, layer1a_db_path),
        l1b_write_transaction(l1b_conn, commit=commit),
    ):
        _validate_latest_link_contract(l1b_conn)
        watermark = ""
        if not full:
            row = l1b_conn.execute(
                "SELECT MAX(trade_date) FROM market_cap_daily"
            ).fetchone()
            if row[0]:
                watermark = row[0].replace("-", "")
                l1b_conn.execute(
                    "DELETE FROM market_cap_daily WHERE trade_date >= ?", (row[0],)
                )
        else:
            l1b_conn.execute("DELETE FROM market_cap_daily")
        common_rows = l1b_conn.execute(
            """
            SELECT c.stock_code, q.bas_dd, q.mktcap,
                   p.isu_cd AS preferred_isu_cd, p.mktcap AS preferred_mktcap
            FROM corp AS c
            JOIN l1a.krx_daily_quote AS q ON q.isu_cd = c.stock_code
            LEFT JOIN l1a.krx_daily_quote AS p
              ON p.bas_dd = q.bas_dd
             AND substr(p.isu_cd, 1, 5) = substr(c.stock_code, 1, 5)
             AND p.isu_cd <> c.stock_code
            WHERE q.bas_dd >= ?
            ORDER BY c.stock_code, q.bas_dd, p.isu_cd
            """,
                (watermark,),
            ).fetchall()
        written = 0
        current_key: tuple[str, str] | None = None
        group: list[sqlite3.Row] = []

        def write_group(rows: list[sqlite3.Row]) -> int:
            if not rows:
                return 0
            row = rows[0]
            stock_code = str(row["stock_code"])
            bas_dd = str(row["bas_dd"])
            trade_date = f"{bas_dd[:4]}-{bas_dd[4:6]}-{bas_dd[6:8]}"
            common_cap = _market_cap(row["mktcap"], isu_cd=stock_code, trade_date=trade_date)
            preferred_rows = [item for item in rows if item["preferred_isu_cd"] is not None]
            preferred_codes = [str(item["preferred_isu_cd"]) for item in preferred_rows]
            preferred_caps: list[int] = []
            complete = True
            for preferred_code, preferred_row in zip(preferred_codes, preferred_rows, strict=True):
                if (
                    preferred_row["preferred_mktcap"] is None
                    or not str(preferred_row["preferred_mktcap"]).strip()
                ):
                    complete = False
                    break
                preferred_caps.append(
                    _market_cap(
                        preferred_row["preferred_mktcap"],
                        isu_cd=preferred_code,
                        trade_date=trade_date,
                    )
                )
            if not preferred_codes:
                preferred_cap: int | None = 0
                total_cap: int | None = common_cap
            elif complete:
                preferred_cap = sum(preferred_caps)
                total_cap = common_cap + preferred_cap
            else:
                preferred_cap = None
                total_cap = None
            l1b_conn.execute(
                """INSERT INTO market_cap_daily
                   (stock_code, trade_date, common_market_cap, preferred_market_cap,
                    total_market_cap, preferred_issue_count, preferred_issues_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    stock_code,
                    trade_date,
                    common_cap,
                    preferred_cap,
                    total_cap,
                    len(preferred_codes),
                    json.dumps(preferred_codes, ensure_ascii=False),
                ),
            )
            return 1

        for row in common_rows:
            key = (str(row["stock_code"]), str(row["bas_dd"]))
            if current_key is not None and key != current_key:
                written += write_group(group)
                group = []
            current_key = key
            group.append(row)
        written += write_group(group)
        return written
