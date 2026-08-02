"""Read-only B-stage probes for a deliberately small set of L2a indicators.

This is not a calculation runner and it never creates published L2 tables.
It proves that L1b facts satisfy the B-stage identity, receipt, currency, and
period contracts before handing explicit values to a pure formula function.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from mystock.domain.period import period_end, period_months, period_start
from mystock.l2a.formulas import profitability, solvency

GateStatus = Literal[
    "eligible",
    "blocked_identity_conflict",
    "blocked_receipt_invalid",
    "blocked_cross_statement_mismatch",
    "missing_payload",
]
CalculationStatus = Literal["ok", "missing", "not_applicable", "invalid_input"]

_STATEMENT_TABLES = {
    "bs": "l1b_dart_fs_bs",
    "is": "l1b_dart_fs_is",
    "cf": "l1b_dart_fs_cf",
}
_INDICATORS = {
    "operating_profit_margin": ("same_period", ("is",)),
    "debt_to_equity_ratio": ("same_period", ("bs",)),
    "return_on_equity": ("annual_only", ("bs", "is")),
}


@dataclass(frozen=True)
class ProbeResult:
    """One in-memory probe result; no persistence or publication is implied."""

    indicator_code: str
    corp_code: str
    bsns_year: str
    reprt_code: str
    eligibility: GateStatus
    value: Decimal | None = None
    status: CalculationStatus | None = None
    reason_code: str | None = None
    basis: Literal["annual", "quarter"] | None = None


@dataclass(frozen=True)
class _Report:
    calendar: sqlite3.Row
    statements: dict[str, sqlite3.Row]


def _blocked(
    indicator_code: str,
    corp_code: str,
    bsns_year: str,
    reprt_code: str,
    eligibility: GateStatus,
    reason_code: str,
) -> ProbeResult:
    return ProbeResult(
        indicator_code, corp_code, bsns_year, reprt_code, eligibility, reason_code=reason_code
    )


def _calculation(
    indicator_code: str,
    corp_code: str,
    bsns_year: str,
    reprt_code: str,
    value: Decimal | None,
    status: CalculationStatus,
    reason_code: str | None,
) -> ProbeResult:
    return ProbeResult(
        indicator_code,
        corp_code,
        bsns_year,
        reprt_code,
        "eligible",
        value,
        status,
        reason_code,
        "annual" if reprt_code == "11011" else "quarter",
    )


def _selected_report(
    conn: sqlite3.Connection,
    *,
    indicator_code: str,
    corp_code: str,
    bsns_year: str,
    reprt_code: str,
    required_statements: tuple[str, ...],
) -> _Report | ProbeResult:
    calendar = conn.execute(
        """SELECT * FROM l1b_dart_fiscal_calendar
           WHERE corp_code = ? AND bsns_year = ?""",
        (corp_code, bsns_year),
    ).fetchone()
    if calendar is None:
        return _blocked(
            indicator_code,
            corp_code,
            bsns_year,
            reprt_code,
            "blocked_identity_conflict",
            "missing_fiscal_calendar",
        )

    quarantined = conn.execute(
        """SELECT reason_code FROM l1b_dart_financial_quarantine
           WHERE corp_code = ? AND bsns_year = ? AND reprt_code = ?
           ORDER BY fetch_id DESC, reason_code LIMIT 1""",
        (corp_code, bsns_year, reprt_code),
    ).fetchone()
    if quarantined is not None:
        return _blocked(
            indicator_code,
            corp_code,
            bsns_year,
            reprt_code,
            "blocked_receipt_invalid",
            str(quarantined["reason_code"]),
        )

    statements: dict[str, sqlite3.Row] = {}
    for name, table in _STATEMENT_TABLES.items():
        row = conn.execute(
            f"""SELECT * FROM {table}
                WHERE corp_code = ? AND bsns_year = ? AND reprt_code = ?""",
            (corp_code, bsns_year, reprt_code),
        ).fetchone()
        if row is not None:
            statements[name] = row
    if not statements:
        return _blocked(
            indicator_code,
            corp_code,
            bsns_year,
            reprt_code,
            "missing_payload",
            "selected_financial_payload_missing",
        )

    fs_divs = {str(row["fs_div"]) for row in statements.values()}
    receipts = {str(row["source_rcept_no"]).strip() for row in statements.values()}
    if len(fs_divs) != 1 or len(receipts) != 1 or "" in receipts:
        return _blocked(
            indicator_code,
            corp_code,
            bsns_year,
            reprt_code,
            "blocked_cross_statement_mismatch",
            "source_receipt_mismatch",
        )
    fs_div = next(iter(fs_divs))
    receipt = next(iter(receipts))
    provenance = conn.execute(
        """SELECT payload_rcept_no FROM l1b_dart_financial_provenance
           WHERE corp_code = ? AND bsns_year = ? AND reprt_code = ? AND fs_div = ?""",
        (corp_code, bsns_year, reprt_code, fs_div),
    ).fetchone()
    if provenance is None:
        return _blocked(
            indicator_code,
            corp_code,
            bsns_year,
            reprt_code,
            "blocked_receipt_invalid",
            "financial_provenance_missing",
        )
    if str(provenance["payload_rcept_no"]).strip() != receipt:
        return _blocked(
            indicator_code,
            corp_code,
            bsns_year,
            reprt_code,
            "blocked_receipt_invalid",
            "source_receipt_not_latest_payload",
        )
    currencies = {str(row["currency"]).strip() for row in statements.values()}
    if currencies != {"KRW"}:
        return _blocked(
            indicator_code,
            corp_code,
            bsns_year,
            reprt_code,
            "blocked_receipt_invalid",
            "unsupported_or_mixed_currency",
        )
    period_problem = _period_problem(
        calendar,
        statements,
        reprt_code=reprt_code,
        required_statements=required_statements,
    )
    if period_problem is not None:
        return _blocked(
            indicator_code,
            corp_code,
            bsns_year,
            reprt_code,
            "blocked_identity_conflict",
            period_problem,
        )
    return _Report(calendar, statements)


def _period_problem(
    calendar: sqlite3.Row,
    statements: dict[str, sqlite3.Row],
    *,
    reprt_code: str,
    required_statements: tuple[str, ...],
) -> str | None:
    """Verify the calendar and only the statements consumed by this indicator.

    Receipt and currency are report-level A2 invariants, so they cover every
    present BS/IS/CF row.  Period checks deliberately cover only consumed
    statements: interim IS is a standalone quarter while CF is year-to-date,
    and these three probes never combine either one with CF.
    """
    try:
        fiscal_month = int(calendar["fiscal_month"])
        expected_end = period_end(str(calendar["bsns_year"]), reprt_code, fiscal_month)
        if reprt_code == "11011":
            calendar_months = int(calendar["period_months"])
            calendar_start = period_start(expected_end, calendar_months)
            if str(calendar["period_end"]) != expected_end.isoformat() or str(
                calendar["period_start"]
            ) != (calendar_start.isoformat() if calendar_start else None):
                return "calendar_period_mismatch"
        expected_ends: set[str] = set()
        for name in required_statements:
            row = statements.get(name)
            if row is None:
                continue
            statement = {"bs": "BS", "is": "IS", "cf": "CF"}[name]
            expected_months = period_months(statement, reprt_code)
            expected_start = period_start(expected_end, expected_months)
            if (
                reprt_code == "11011"
                and statement in {"IS", "CF"}
                and int(calendar["period_months"]) != expected_months
            ):
                return "calendar_statement_period_mismatch"
            if (
                str(row["period_end"]) != expected_end.isoformat()
                or row["period_months"] != expected_months
                or row["period_start"] != (expected_start.isoformat() if expected_start else None)
            ):
                return "statement_period_mismatch"
            expected_ends.add(str(row["period_end"]))
        if len(expected_ends) > 1:
            return "required_statement_period_end_mismatch"
    except (KeyError, TypeError, ValueError):
        return "invalid_period_identity"
    return None


def _missing(
    indicator_code: str,
    corp_code: str,
    bsns_year: str,
    reprt_code: str,
    input_name: str,
) -> ProbeResult:
    return _calculation(
        indicator_code,
        corp_code,
        bsns_year,
        reprt_code,
        None,
        "missing",
        f"missing_{input_name}",
    )


def probe_indicator(
    conn: sqlite3.Connection,
    *,
    indicator_code: str,
    corp_code: str,
    bsns_year: str,
    reprt_code: str,
) -> ProbeResult:
    """Probe one explicit L1b reporting slot without writing any database state.

    Blocking eligibility exits happen before formula dispatch.  In particular,
    absence of a fiscal-calendar proof, a quarantined latest payload, receipt
    disagreement, or non-KRW statement data never reaches a formula.
    """
    try:
        period_policy, required = _INDICATORS[indicator_code]
    except KeyError as exc:
        raise ValueError(f"unsupported probe indicator: {indicator_code}") from exc
    if period_policy == "annual_only" and reprt_code != "11011":
        return _calculation(
            indicator_code,
            corp_code,
            bsns_year,
            reprt_code,
            None,
            "not_applicable",
            "interim_period",
        )

    current = _selected_report(
        conn,
        indicator_code=indicator_code,
        corp_code=corp_code,
        bsns_year=bsns_year,
        reprt_code=reprt_code,
        required_statements=required,
    )
    if isinstance(current, ProbeResult):
        return current
    for statement in required:
        if statement not in current.statements:
            return _missing(indicator_code, corp_code, bsns_year, reprt_code, statement)

    if indicator_code == "operating_profit_margin":
        row = current.statements["is"]
        if row["operating_profit"] is None:
            return _missing(indicator_code, corp_code, bsns_year, reprt_code, "operating_profit")
        if row["revenue"] is None:
            return _missing(indicator_code, corp_code, bsns_year, reprt_code, "revenue")
        value, status, reason = profitability.calculate_operating_profit_margin(
            operating_profit=row["operating_profit"], revenue=row["revenue"]
        )
        return _calculation(indicator_code, corp_code, bsns_year, reprt_code, value, status, reason)

    if indicator_code == "debt_to_equity_ratio":
        row = current.statements["bs"]
        if row["total_liabilities"] is None:
            return _missing(indicator_code, corp_code, bsns_year, reprt_code, "total_liabilities")
        if row["total_equity"] is None:
            return _missing(indicator_code, corp_code, bsns_year, reprt_code, "total_equity")
        value, status, reason = solvency.calculate_debt_to_equity_ratio(
            total_liabilities=row["total_liabilities"], total_equity=row["total_equity"]
        )
        return _calculation(indicator_code, corp_code, bsns_year, reprt_code, value, status, reason)

    current_bs = current.statements["bs"]
    current_is = current.statements["is"]
    if current_is["net_income_parent"] is None:
        return _missing(indicator_code, corp_code, bsns_year, reprt_code, "net_income_parent")
    if current_bs["total_equity"] is None:
        return _missing(indicator_code, corp_code, bsns_year, reprt_code, "total_equity")
    value, status, reason = profitability.calculate_return_on_equity(
        net_income_parent=current_is["net_income_parent"], total_equity=current_bs["total_equity"]
    )
    return _calculation(indicator_code, corp_code, bsns_year, reprt_code, value, status, reason)
