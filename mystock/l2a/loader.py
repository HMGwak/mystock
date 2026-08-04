"""Materialize one report-grain Layer 1b read snapshot."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from types import MappingProxyType


@dataclass(frozen=True, slots=True)
class ReportSnapshot:
    corp_code: str
    period_end: str
    reprt_code: str
    dart_bsns_year: str
    period_months: int | None
    identity_status: str
    statements: Mapping[str, Mapping[str, object]]
    prior_statements: Mapping[str, Mapping[str, object]]
    market_cap: Mapping[str, int | None]
    dividends: Mapping[str, Mapping[str, object]]
    beta: float | None
    quarantine_reason: str | None


@dataclass(frozen=True, slots=True)
class ReferenceStore:
    risk_free: tuple[Mapping[str, object], ...]
    erp: tuple[Mapping[str, object], ...]
    tax_brackets: Mapping[str, object]
    rates: Mapping[str, tuple[tuple[str, float], ...]]


@dataclass(frozen=True, slots=True)
class L1bSnapshot:
    reports: tuple[ReportSnapshot, ...]
    reference: ReferenceStore


def _row_dict(row: sqlite3.Row) -> Mapping[str, object]:
    return MappingProxyType({str(key): row[key] for key in row.keys()})


def load_reference_store(conn: sqlite3.Connection | None = None) -> ReferenceStore:
    reference_dir = Path(__file__).parents[1] / "reference"

    def read(name: str) -> dict[str, object]:
        return json.loads((reference_dir / name).read_text(encoding="utf-8"))

    risk_free = read("risk_free.json")
    erp = read("erp.json")
    tax = read("tax_brackets.json")
    rates: dict[str, tuple[tuple[str, float], ...]] = {}
    if conn is not None:
        try:
            rate_rows = conn.execute(
                "SELECT rate_type, trade_date, yield FROM rate_daily ORDER BY trade_date"
            ).fetchall()
        except sqlite3.OperationalError:
            rate_rows = []
        grouped: dict[str, list[tuple[str, float]]] = {}
        for rate_type, trade_date, y in rate_rows:
            grouped.setdefault(str(rate_type), []).append((str(trade_date), float(y)))
        rates = {k: tuple(v) for k, v in grouped.items()}
    return ReferenceStore(
        risk_free=tuple(risk_free["entries"]),
        erp=tuple(erp["entries"]),
        tax_brackets=MappingProxyType(tax["years"]),
        rates=MappingProxyType(rates),
    )


def _prior_year(period_end: str) -> str:
    current = date.fromisoformat(period_end)
    try:
        return current.replace(year=current.year - 1).isoformat()
    except ValueError:
        return current.replace(year=current.year - 1, day=28).isoformat()


def load_l1b_snapshot(conn: sqlite3.Connection) -> L1bSnapshot:
    """Read the complete current report universe inside the caller's snapshot."""
    statement_rows: dict[
        tuple[str, str, str],
        dict[str, Mapping[str, object]],
    ] = {}
    for table in ("fs_bs", "fs_is", "fs_cf"):
        for row in conn.execute(
            f"SELECT * FROM {table} ORDER BY corp_code,period_end,reprt_code"
        ):
            key = (str(row["corp_code"]), str(row["period_end"]), str(row["reprt_code"]))
            statement_rows.setdefault(key, {})[table] = _row_dict(row)

    quarantine: dict[tuple[str, str, str], str] = {}
    for row in conn.execute(
        """
        SELECT corp_code,dart_bsns_year,reprt_code,reason_code
        FROM financial_quarantine
        ORDER BY corp_code,dart_bsns_year,reprt_code,fetch_id DESC,reason_code
        """
    ):
        key = (
            str(row["corp_code"]),
            str(row["dart_bsns_year"]),
            str(row["reprt_code"]),
        )
        quarantine.setdefault(key, str(row["reason_code"]))

    stock_codes = {
        str(row["corp_code"]): (None if row["stock_code"] is None else str(row["stock_code"]))
        for row in conn.execute("SELECT corp_code,stock_code FROM corp")
    }
    market_cap_cache: dict[tuple[str, str], Mapping[str, int | None]] = {}

    def market_cap_at(
        stock_code: str | None, period_end: str
    ) -> Mapping[str, int | None]:
        empty: Mapping[str, int | None] = MappingProxyType(
            {"common_market_cap": None, "preferred_market_cap": None, "total_market_cap": None}
        )
        if stock_code is None:
            return empty
        key = (stock_code, period_end)
        if key not in market_cap_cache:
            row = conn.execute(
                """
                SELECT common_market_cap, preferred_market_cap, total_market_cap
                FROM market_cap_daily
                WHERE stock_code=? AND trade_date<=?
                ORDER BY trade_date DESC LIMIT 1
                """,
                (stock_code, period_end),
            ).fetchone()
            if row is None:
                market_cap_cache[key] = empty
            else:
                market_cap_cache[key] = MappingProxyType(
                    {
                        "common_market_cap": row[0],
                        "preferred_market_cap": row[1],
                        "total_market_cap": row[2],
                    }
                )
        return market_cap_cache[key]

    dividends_by_key: dict[tuple[str, str], dict[str, Mapping[str, object]]] = {}
    try:
        dividend_rows = conn.execute(
            "SELECT corp_code, period_end, stock_kind, dps, dividend_yield FROM dividend"
        )
    except sqlite3.OperationalError:
        dividend_rows = []
    for corp_code, period_end, stock_kind, dps, dividend_yield in dividend_rows:
        dividends_by_key.setdefault((corp_code, period_end), {})[stock_kind] = (
            MappingProxyType({"dps": dps, "dividend_yield": dividend_yield})
        )

    beta_by_key: dict[tuple[str, str], float] = {}
    try:
        beta_rows = conn.execute(
            "SELECT stock_code, period_end, beta_blume FROM stock_beta"
        )
    except sqlite3.OperationalError:
        beta_rows = []
    for stock_code, period_end, beta_blume in beta_rows:
        beta_by_key[(stock_code, period_end)] = float(beta_blume)

    reports: list[ReportSnapshot] = []
    for row in conn.execute(
        """
        SELECT corp_code,period_end,reprt_code,dart_bsns_year,
               period_months,identity_status
        FROM fiscal_period
        ORDER BY corp_code,period_end,reprt_code
        """
    ):
        report_key = (
            str(row["corp_code"]),
            str(row["period_end"]),
            str(row["reprt_code"]),
        )
        quarantine_key = (
            str(row["corp_code"]),
            str(row["dart_bsns_year"]),
            str(row["reprt_code"]),
        )
        prior_key = (report_key[0], _prior_year(report_key[1]), report_key[2])
        reports.append(
            ReportSnapshot(
                corp_code=report_key[0],
                period_end=report_key[1],
                reprt_code=report_key[2],
                dart_bsns_year=quarantine_key[1],
                period_months=(
                    None if row["period_months"] is None else int(row["period_months"])
                ),
                identity_status=str(row["identity_status"]),
                statements=MappingProxyType(statement_rows.get(report_key, {})),
                prior_statements=MappingProxyType(statement_rows.get(prior_key, {})),
                market_cap=market_cap_at(
                    stock_codes.get(report_key[0]), report_key[1]
                ),
                dividends=MappingProxyType(dividends_by_key.get(report_key[:2], {})),
                beta=beta_by_key.get(
                    (stock_codes.get(report_key[0]) or "", report_key[1])
                ),
                quarantine_reason=quarantine.get(quarantine_key),
            )
        )
    return L1bSnapshot(tuple(reports), load_reference_store(conn))
