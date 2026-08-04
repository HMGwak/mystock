"""stock_beta: weekly-return OLS beta vs the listing-market composite index.

Reads only L1b tables (price_daily, index_daily, corp, fiscal_period).
Window: trailing 104 weekly returns ending at each report period_end;
minimum 52 paired observations. Blume adjustment stored alongside raw.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

from mystock.l1b import l1b_write_transaction

_WINDOW_WEEKS = 104
_MIN_OBSERVATIONS = 52
_METHOD = "weekly_104w_price_return"


def _iso_week(day: date) -> tuple[int, int]:
    iso = day.isocalendar()
    return (iso.year, iso.week)


def _weekly_closes(rows: list[tuple[str, float]]) -> list[tuple[date, float]]:
    weekly: dict[tuple[int, int], tuple[date, float]] = {}
    for trade_date, close in rows:
        day = date.fromisoformat(trade_date)
        key = _iso_week(day)
        if key not in weekly or weekly[key][0] < day:
            weekly[key] = (day, close)
    return sorted(weekly.values(), key=lambda item: item[0])


def _weekly_returns(
    weekly: list[tuple[date, float]],
) -> dict[tuple[int, int], tuple[date, float]]:
    returns: dict[tuple[int, int], tuple[date, float]] = {}
    for (_prev_day, prev_close), (day, close) in zip(
        weekly, weekly[1:], strict=False
    ):
        if prev_close > 0:
            returns[_iso_week(day)] = (day, close / prev_close - 1)
    return returns


def _beta(
    stock_returns: dict[tuple[int, int], tuple[date, float]],
    index_returns: dict[tuple[int, int], tuple[date, float]],
    period_end: date,
) -> tuple[float, int] | None:
    pairs: list[tuple[float, float]] = []
    for week, (day, stock_ret) in sorted(stock_returns.items(), key=lambda kv: kv[1][0]):
        if day > period_end:
            continue
        index_point = index_returns.get(week)
        if index_point is not None:
            pairs.append((stock_ret, index_point[1]))
    window = pairs[-_WINDOW_WEEKS:]
    if len(window) < _MIN_OBSERVATIONS:
        return None
    xs = [p[1] for p in window]
    ys = [p[0] for p in window]
    n = len(window)
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    var_x = sum((x - mean_x) ** 2 for x in xs)
    if var_x == 0:
        return None
    cov = sum((x - mean_x) * (y - mean_y) for x, y in window)
    return cov / var_x, n


def derive_stock_beta(
    l1b_conn: sqlite3.Connection,
    layer1a_path: Path | str,
    *,
    commit: bool = True,
    full: bool = False,
) -> int:
    del layer1a_path
    index_weekly: dict[str, dict[tuple[int, int], tuple[date, float]]] = {}
    for index_name in ("KOSPI", "KOSDAQ"):
        rows = l1b_conn.execute(
            "SELECT trade_date, close_price FROM index_daily "
            "WHERE index_name=? ORDER BY trade_date",
            (index_name,),
        ).fetchall()
        index_weekly[index_name] = _weekly_returns(_weekly_closes(rows))

    period_ends_by_stock: dict[str, set[date]] = {}
    for _corp_code, stock_code, period_end in l1b_conn.execute(
        "SELECT c.corp_code, c.stock_code, fp.period_end "
        "FROM corp c JOIN fiscal_period fp ON fp.corp_code = c.corp_code"
    ):
        period_ends_by_stock.setdefault(stock_code, set()).add(
            date.fromisoformat(period_end)
        )

    existing: set[tuple[str, str]] = set()
    if not full:
        existing = {
            (stock_code, period_end)
            for stock_code, period_end in l1b_conn.execute(
                "SELECT stock_code, period_end FROM stock_beta"
            )
        }

    rows_out: list[tuple[object, ...]] = []
    stock_rows = l1b_conn.execute(
        "SELECT stock_code, trade_date, close_price, mkt_nm FROM price_daily "
        "ORDER BY stock_code, trade_date"
    )
    current_stock: str | None = None
    current_rows: list[tuple[str, float]] = []
    current_mkt = "KOSPI"

    def flush() -> None:
        if current_stock is None or current_stock not in period_ends_by_stock:
            return
        stock_returns = _weekly_returns(_weekly_closes(current_rows))
        benchmark = "KOSDAQ" if current_mkt == "KOSDAQ" else "KOSPI"
        benchmark_returns = index_weekly[benchmark]
        for period_end in sorted(period_ends_by_stock[current_stock]):
            if not full and (current_stock, period_end.isoformat()) in existing:
                continue
            result = _beta(stock_returns, benchmark_returns, period_end)
            if result is None:
                continue
            beta_raw, observations = result
            rows_out.append(
                (
                    current_stock,
                    period_end.isoformat(),
                    benchmark,
                    round(beta_raw, 6),
                    round(0.67 * beta_raw + 0.33, 6),
                    observations,
                    _METHOD,
                )
            )

    for stock_code, trade_date, close_price, mkt_nm in stock_rows:
        if stock_code != current_stock:
            flush()
            current_stock = stock_code
            current_rows = []
            current_mkt = mkt_nm
        current_rows.append((trade_date, float(close_price)))
    flush()

    with l1b_write_transaction(l1b_conn, commit=commit):
        if full:
            l1b_conn.execute("DELETE FROM stock_beta")
        l1b_conn.executemany(
            "INSERT INTO stock_beta (stock_code, period_end, benchmark, "
            "beta_raw, beta_blume, observations, method) "
            "VALUES (?,?,?,?,?,?,?)",
            rows_out,
        )
    return len(rows_out)
