"""B-stage L2a probes: no L2 DDL, publication, or live ingestion."""

from __future__ import annotations

import json
import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest

from mystock.db.derive.accounts import derive_accounts
from mystock.db.ingestion.dart.load import load_financials
from mystock.db.storage.connection import open_layer1a, open_layer1b
from mystock.domain.period import period_end, period_months, period_start
from mystock.l2a.formulas import profitability, solvency
from mystock.l2a.probe import probe_indicator

_FIXTURES = Path(__file__).parent / "fixtures"


def _open(tmp_path: Path) -> sqlite3.Connection:
    return open_layer1b(tmp_path / "layer1b.db")


def _calendar(
    conn: sqlite3.Connection,
    year: str,
    *,
    source: str = "annual_report",
    fiscal_month: int = 12,
    months: int = 12,
) -> None:
    end = period_end(year, "11011", fiscal_month)
    start = period_start(end, months)
    conn.execute(
        """INSERT INTO l1b_dart_fiscal_calendar
           (corp_code, bsns_year, fiscal_month, period_start, period_end, period_months,
            source, evidence_rcept_no, acc_mt_observed, verified_filings)
           VALUES ('c1', ?, ?, ?, ?, ?, ?, 'calendar', 12, 1)""",
        (year, fiscal_month, start.isoformat(), end.isoformat(), months, source),
    )


def _provenance(
    conn: sqlite3.Connection, year: str, report: str, receipt: str, fs_div: str
) -> None:
    conn.execute(
        """INSERT INTO l1b_dart_financial_provenance
           (corp_code, bsns_year, reprt_code, fs_div, fetch_id, fetched_at, raw_file,
            payload_rcept_no, payload_sha256, http_status, api_status, api_message)
           VALUES ('c1', ?, ?, ?, ?, '2026-03-01T00:00:00+00:00', 'fixture.json',
                   ?, 'sha', 200, '000', 'ok')""",
        (year, report, fs_div, int(year) * 10 + int(report[-1]), receipt),
    )


def _bs(
    conn: sqlite3.Connection,
    year: str,
    report: str,
    receipt: str,
    *,
    liabilities: int | None = 50,
    equity: int | None = 100,
    fs_div: str = "CFS",
    currency: str | None = "KRW",
    fiscal_month: int = 12,
) -> None:
    end = period_end(year, report, fiscal_month)
    conn.execute(
        """INSERT INTO l1b_dart_fs_bs
           (corp_code, bsns_year, reprt_code, fs_div, period_end, period_start, period_months,
            currency, total_liabilities, total_equity, source_rcept_no)
           VALUES ('c1', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            year,
            report,
            fs_div,
            end.isoformat(),
            None,
            None,
            currency,
            liabilities,
            equity,
            receipt,
        ),
    )


def _is(
    conn: sqlite3.Connection,
    year: str,
    report: str,
    receipt: str,
    *,
    operating_profit: int | None = 20,
    revenue: int | None = 100,
    net_income: int | None = 30,
    net_income_parent: int | None = 30,
    fs_div: str = "CFS",
    currency: str | None = "KRW",
    fiscal_month: int = 12,
) -> None:
    end = period_end(year, report, fiscal_month)
    months = period_months("IS", report)
    start = period_start(end, months)
    conn.execute(
        """INSERT INTO l1b_dart_fs_is
           (corp_code, bsns_year, reprt_code, fs_div, sj_div, period_end, period_start,
            period_months, currency, net_income, net_income_parent, operating_profit, revenue,
            source_rcept_no)
           VALUES ('c1', ?, ?, ?, 'IS', ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            year,
            report,
            fs_div,
            end.isoformat(),
            start.isoformat() if start else None,
            months,
            currency,
            net_income,
            net_income_parent,
            operating_profit,
            revenue,
            receipt,
        ),
    )


def _cf(
    conn: sqlite3.Connection, year: str, report: str, receipt: str, *, fiscal_month: int = 12
) -> None:
    end = period_end(year, report, fiscal_month)
    months = period_months("CF", report)
    start = period_start(end, months)
    conn.execute(
        """INSERT INTO l1b_dart_fs_cf
           (corp_code, bsns_year, reprt_code, fs_div, period_end, period_start, period_months,
            currency, cfo, source_rcept_no)
           VALUES ('c1', ?, ?, 'CFS', ?, ?, ?, 'KRW', 1, ?)""",
        (year, report, end.isoformat(), start.isoformat() if start else None, months, receipt),
    )


def _report(
    conn: sqlite3.Connection,
    year: str,
    *,
    report: str = "11011",
    receipt: str | None = None,
    fs_div: str = "CFS",
    source: str = "annual_report",
    fiscal_month: int = 12,
    months: int = 12,
    liabilities: int | None = 50,
    equity: int | None = 100,
    operating_profit: int | None = 20,
    revenue: int | None = 100,
    net_income: int | None = 30,
    net_income_parent: int | None = 30,
    currency: str | None = "KRW",
) -> str:
    receipt = receipt or f"r{year}-{report}"
    _calendar(conn, year, source=source, fiscal_month=fiscal_month, months=months)
    _provenance(conn, year, report, receipt, fs_div)
    _bs(
        conn,
        year,
        report,
        receipt,
        liabilities=liabilities,
        equity=equity,
        fs_div=fs_div,
        currency=currency,
        fiscal_month=fiscal_month,
    )
    _is(
        conn,
        year,
        report,
        receipt,
        operating_profit=operating_profit,
        revenue=revenue,
        net_income=net_income,
        net_income_parent=net_income_parent,
        fs_div=fs_div,
        currency=currency,
        fiscal_month=fiscal_month,
    )
    return receipt


def test_formula_functions_are_decimal_only_and_have_stable_statuses() -> None:
    assert profitability.calculate_operating_profit_margin(
        operating_profit="25", revenue="100"
    ) == (Decimal("0.25"), "ok", None)
    assert solvency.calculate_debt_to_equity_ratio(total_liabilities=5, total_equity=0) == (
        None,
        "missing",
        "zero_denominator",
    )
    assert profitability.calculate_return_on_equity(net_income_parent=5, total_equity=-1) == (
        None,
        "invalid_input",
        "negative_denominator",
    )
    assert profitability.calculate_operating_profit_margin(operating_profit=1.0, revenue=2) == (
        None,
        "invalid_input",
        "invalid_amount",
    )


def test_latest_correction_of_correction_uses_fixed_l1a_fixture_amounts(tmp_path: Path) -> None:
    """Manual fixture cross-check: latest raw values are 70, 130, 40, 200, and 30."""
    l1a = open_layer1a(tmp_path / "layer1a.db")
    l1b = _open(tmp_path)
    try:
        _calendar(l1b, "2025")
        old_path = _FIXTURES / "l1a_financial_correction_old.json"
        latest_path = _FIXTURES / "l1a_financial_correction_latest.json"
        old = json.loads(old_path.read_text())
        latest = json.loads(latest_path.read_text())
        # Same fetched_at for correction and correction-2 proves the fetch-id tie breaker.
        load_financials(
            l1a,
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
            fs_div="CFS",
            rows=old["list"],
            api_status="000",
            api_message="ok",
            fetched_at="2026-03-01T00:00:00+00:00",
            http_status=200,
            raw_file=str(old_path),
        )
        correction = [dict(row, rcept_no="correction-1") for row in latest["list"]]
        load_financials(
            l1a,
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
            fs_div="CFS",
            rows=correction,
            api_status="000",
            api_message="ok",
            fetched_at="2026-04-01T00:00:00+00:00",
            http_status=200,
            raw_file="correction-1.json",
        )
        load_financials(
            l1a,
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
            fs_div="CFS",
            rows=latest["list"],
            api_status="000",
            api_message="ok",
            fetched_at="2026-04-01T00:00:00+00:00",
            http_status=200,
            raw_file=str(latest_path),
        )
        assert derive_accounts(l1b, tmp_path / "layer1a.db") == 2
        assert tuple(
            l1b.execute(
                "SELECT total_liabilities, total_equity, source_rcept_no FROM l1b_dart_fs_bs"
            ).fetchone()
        ) == (70, 130, "correction-2")
        assert tuple(
            l1b.execute(
                "SELECT operating_profit, revenue, net_income, net_income_parent, source_rcept_no "
                "FROM l1b_dart_fs_is"
            ).fetchone()
        ) == (40, 200, 30, 30, "correction-2")
        assert probe_indicator(
            l1b,
            indicator_code="operating_profit_margin",
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
        ).value == Decimal("0.2")
        assert probe_indicator(
            l1b,
            indicator_code="return_on_equity",
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
        ).value == Decimal(30) / Decimal(130)
    finally:
        l1a.close()
        l1b.close()


def test_normal_and_late_nonfinancial_filing_correction_do_not_block_probe(tmp_path: Path) -> None:
    conn = _open(tmp_path)
    try:
        receipt = _report(conn, "2025", receipt="financial-receipt")
        conn.executemany(
            """INSERT INTO l1b_dart_filing
               (rcept_no, corp_code, bsns_year, reprt_code, rcept_date,
                is_correction, correction_kind)
               VALUES (?, 'c1', '2025', '11011', ?, ?, ?)""",
            [
                (receipt, "20260301", 0, None),
                ("later-non-financial", "20260401", 1, "기재정정"),
            ],
        )
        result = probe_indicator(
            conn,
            indicator_code="operating_profit_margin",
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
        )
        assert (result.eligibility, result.value, result.status) == (
            "eligible",
            Decimal("0.2"),
            "ok",
        )
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("indicator", "expected"),
    [
        ("operating_profit_margin", Decimal("0.2")),
        ("debt_to_equity_ratio", Decimal("0.5")),
        ("return_on_equity", Decimal("0.3")),
    ],
)
def test_three_probe_indicators_and_ofs_fallback(
    tmp_path: Path, indicator: str, expected: Decimal
) -> None:
    conn = _open(tmp_path)
    try:
        _report(conn, "2025", fs_div="OFS", equity=100)
        result = probe_indicator(
            conn, indicator_code=indicator, corp_code="c1", bsns_year="2025", reprt_code="11011"
        )
        assert (result.eligibility, result.value, result.status) == ("eligible", expected, "ok")
    finally:
        conn.close()


def test_roe_uses_cfs_parent_income_not_total_net_income(tmp_path: Path) -> None:
    conn = _open(tmp_path)
    try:
        _report(conn, "2025", fs_div="CFS", equity=100, net_income=30, net_income_parent=20)
        result = probe_indicator(
            conn,
            indicator_code="return_on_equity",
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
        )
        assert (result.value, result.status) == (Decimal("0.2"), "ok")
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("source", "fiscal_month", "months"),
    [("annual_report", 6, 12), ("carried_forward", 12, 12)],
)
def test_proven_fiscal_calendar_not_corp_acc_mt_controls_eligibility(
    tmp_path: Path, source: str, fiscal_month: int, months: int
) -> None:
    conn = _open(tmp_path)
    try:
        _report(conn, "2025", source=source, fiscal_month=fiscal_month, months=months)
        # No l1b_dart_corp row: financial probes also cover the 301 outside it.
        result = probe_indicator(
            conn,
            indicator_code="debt_to_equity_ratio",
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
        )
        assert (result.eligibility, result.value) == ("eligible", Decimal("0.5"))
    finally:
        conn.close()


@pytest.mark.parametrize("reason", ["ACC_MT_MISMATCH", "FISCAL_CHANGE", "API_YEAR_MISMATCH"])
def test_missing_calendar_identity_cases_block_before_formula(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    conn = _open(tmp_path)
    try:
        _report(conn, "2025")
        conn.execute(
            """INSERT INTO l1b_identity_quarantine
               (corp_code, bsns_year, rcept_no, reason_code, blocks_calculation, detector_version,
                resolution_status)
               VALUES ('c1', '2025', ?, ?, 1, 'test', 'open')""",
            (reason, reason),
        )
        conn.commit()
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("DELETE FROM l1b_dart_fiscal_calendar WHERE corp_code = 'c1'")
        monkeypatch.setattr(
            solvency, "calculate_debt_to_equity_ratio", lambda **_: pytest.fail("formula called")
        )
        result = probe_indicator(
            conn,
            indicator_code="debt_to_equity_ratio",
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
        )
        assert (result.eligibility, result.reason_code) == (
            "blocked_identity_conflict",
            "missing_fiscal_calendar",
        )
    finally:
        conn.close()


def test_incomplete_latest_payload_and_cross_statement_receipts_block_without_formula(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = _open(tmp_path)
    try:
        _report(conn, "2025")
        conn.execute(
            """INSERT INTO l1b_dart_financial_quarantine
               VALUES ('c1', '2025', '11011', 'CFS', 1, 'EMPTY_SUCCESS_PAYLOAD', '{}', 'test')"""
        )
        monkeypatch.setattr(
            profitability,
            "calculate_operating_profit_margin",
            lambda **_: pytest.fail("formula called"),
        )
        blocked = probe_indicator(
            conn,
            indicator_code="operating_profit_margin",
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
        )
        assert (blocked.eligibility, blocked.reason_code) == (
            "blocked_receipt_invalid",
            "EMPTY_SUCCESS_PAYLOAD",
        )

        conn.execute("DELETE FROM l1b_dart_financial_quarantine")
        conn.execute("UPDATE l1b_dart_fs_is SET source_rcept_no = 'is'")
        _cf(conn, "2025", "11011", "cf")
        mismatch = probe_indicator(
            conn,
            indicator_code="operating_profit_margin",
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
        )
        assert (mismatch.eligibility, mismatch.reason_code) == (
            "blocked_cross_statement_mismatch",
            "source_receipt_mismatch",
        )
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("operating_profit", "revenue", "currency", "status", "reason"),
    [
        (None, 100, "KRW", "missing", "missing_operating_profit"),
        (20, None, "KRW", "missing", "missing_revenue"),
        (20, 100, "USD", None, "unsupported_or_mixed_currency"),
    ],
)
def test_missing_or_non_krw_input_never_calls_formula(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operating_profit: int | None,
    revenue: int | None,
    currency: str,
    status: str | None,
    reason: str,
) -> None:
    conn = _open(tmp_path)
    try:
        _report(conn, "2025", operating_profit=operating_profit, revenue=revenue, currency=currency)
        monkeypatch.setattr(
            profitability,
            "calculate_operating_profit_margin",
            lambda **_: pytest.fail("formula called"),
        )
        result = probe_indicator(
            conn,
            indicator_code="operating_profit_margin",
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
        )
        assert result.reason_code == reason
        assert result.status == status
        assert result.eligibility == ("eligible" if status else "blocked_receipt_invalid")
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("UPDATE l1b_dart_fs_is SET period_months = 6", "statement_period_mismatch"),
        (
            "UPDATE l1b_dart_fiscal_calendar SET period_end = '2025-11-30'",
            "calendar_period_mismatch",
        ),
    ],
)
def test_period_gate_blocks_formula_before_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sql: str, reason: str
) -> None:
    conn = _open(tmp_path)
    try:
        _report(conn, "2025")
        conn.execute(sql)
        monkeypatch.setattr(
            profitability,
            "calculate_operating_profit_margin",
            lambda **_: pytest.fail("formula called"),
        )
        result = probe_indicator(
            conn,
            indicator_code="operating_profit_margin",
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
        )
        assert (result.eligibility, result.reason_code) == ("blocked_identity_conflict", reason)
    finally:
        conn.close()


def test_fiscal_transition_period_mismatch_blocks_formula(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = _open(tmp_path)
    try:
        _report(conn, "2025", fiscal_month=6, months=6)
        monkeypatch.setattr(
            profitability,
            "calculate_operating_profit_margin",
            lambda **_: pytest.fail("formula called"),
        )
        result = probe_indicator(
            conn,
            indicator_code="operating_profit_margin",
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
        )
        assert (result.eligibility, result.reason_code) == (
            "blocked_identity_conflict",
            "calendar_statement_period_mismatch",
        )
    finally:
        conn.close()


def test_irrelevant_cf_period_does_not_block_same_statement_probe(tmp_path: Path) -> None:
    conn = _open(tmp_path)
    try:
        receipt = _report(conn, "2025")
        _cf(conn, "2025", "11011", receipt)
        conn.execute("UPDATE l1b_dart_fs_cf SET period_months = 6")
        result = probe_indicator(
            conn,
            indicator_code="operating_profit_margin",
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
        )
        assert (result.eligibility, result.value, result.status) == (
            "eligible",
            Decimal("0.2"),
            "ok",
        )
    finally:
        conn.close()


def test_interim_roe_does_not_call_formula(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _open(tmp_path)
    try:
        _report(conn, "2025", report="11013")
        monkeypatch.setattr(
            profitability, "calculate_return_on_equity", lambda **_: pytest.fail("formula called")
        )
        interim = probe_indicator(
            conn,
            indicator_code="return_on_equity",
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11013",
        )
        assert (interim.eligibility, interim.status, interim.reason_code) == (
            "eligible",
            "not_applicable",
            "interim_period",
        )
    finally:
        conn.close()


def test_roe_missing_parent_income_never_calls_formula(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = _open(tmp_path)
    try:
        _report(conn, "2025", net_income=30, net_income_parent=None)
        monkeypatch.setattr(
            profitability, "calculate_return_on_equity", lambda **_: pytest.fail("formula called")
        )
        result = probe_indicator(
            conn,
            indicator_code="return_on_equity",
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
        )
        assert (result.eligibility, result.status, result.reason_code) == (
            "eligible",
            "missing",
            "missing_net_income_parent",
        )
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("equity", "status", "reason"),
    [(0, "missing", "zero_denominator"), (-100, "invalid_input", "negative_denominator")],
)
def test_zero_and_negative_equity_have_formula_statuses(
    tmp_path: Path, equity: int, status: str, reason: str
) -> None:
    conn = _open(tmp_path)
    try:
        _report(conn, "2025", equity=equity)
        for indicator in ("debt_to_equity_ratio", "return_on_equity"):
            result = probe_indicator(
                conn, indicator_code=indicator, corp_code="c1", bsns_year="2025", reprt_code="11011"
            )
            assert (result.eligibility, result.status, result.reason_code, result.value) == (
                "eligible",
                status,
                reason,
                None,
            )
    finally:
        conn.close()


def test_market_cap_contract_is_preserved_but_not_an_input_to_financial_probe(
    tmp_path: Path,
) -> None:
    conn = _open(tmp_path)
    try:
        conn.execute("INSERT INTO l1b_dart_corp VALUES ('listed', '000001', 'X', 'Y', 12, '010')")
        conn.executemany(
            """INSERT INTO l1b_krx_market_cap_daily
               (stock_code, trade_date, common_market_cap, preferred_market_cap, total_market_cap,
                preferred_issue_count, preferred_issues_json)
               VALUES ('000001', ?, 100, ?, ?, 1, '[]')""",
            [("2026-01-02", 20, 120), ("2026-01-03", None, None)],
        )
        rows = conn.execute(
            "SELECT common_market_cap, total_market_cap "
            "FROM l1b_krx_market_cap_daily ORDER BY trade_date"
        ).fetchall()
        assert [tuple(row) for row in rows] == [(100, 120), (100, None)]
        _report(conn, "2025")
        assert probe_indicator(
            conn,
            indicator_code="debt_to_equity_ratio",
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
        ).value == Decimal("0.5")
    finally:
        conn.close()


def test_unknown_indicator_is_an_explicit_exception(tmp_path: Path) -> None:
    conn = _open(tmp_path)
    try:
        with pytest.raises(ValueError, match="unsupported probe indicator"):
            probe_indicator(
                conn, indicator_code="unknown", corp_code="c1", bsns_year="2025", reprt_code="11011"
            )
    finally:
        conn.close()
