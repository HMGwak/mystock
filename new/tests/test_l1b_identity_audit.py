import json
import sqlite3
from pathlib import Path

from mystock.db.derive.fiscal_calendar import analyze_fiscal_calendar, derive_fiscal_calendar
from mystock.db.derive.identity_audit import (
    derive_identity_audit,
    evaluate_unblock_condition,
)
from mystock.db.storage.connection import open_layer1a, open_layer1b


def _fetch(conn: sqlite3.Connection, endpoint: str, key: str) -> int:
    row = conn.execute(
        """
        INSERT INTO fetch (source, endpoint, params_json, fetched_at, row_count)
        VALUES ('dart', ?, ?, ?, 1)
        RETURNING id
        """,
        (endpoint, json.dumps({"key": key}), "2026-01-01T00:00:00+00:00"),
    ).fetchone()
    return int(row[0])


def _company(conn: sqlite3.Connection, corp_code: str, acc_mt: str) -> None:
    fetch_id = _fetch(conn, "company.json", corp_code)
    conn.execute(
        "INSERT INTO dart_company (fetch_id, corp_code, acc_mt) VALUES (?, ?, ?)",
        (fetch_id, corp_code, acc_mt),
    )


def _filing(
    conn: sqlite3.Connection,
    corp_code: str,
    bsns_year: str,
    rcept_no: str,
    reprt_code: str,
    report_nm: str,
    rcept_dt: str = "20260331",
) -> None:
    filing_fetch = _fetch(conn, "list.json", rcept_no)
    conn.execute(
        "INSERT INTO dart_filing (fetch_id, rcept_no, corp_code, report_nm, rcept_dt)"
        " VALUES (?, ?, ?, ?, ?)",
        (filing_fetch, rcept_no, corp_code, report_nm, rcept_dt),
    )
    financial_fetch = _fetch(conn, "fnlttSinglAcntAll.json", f"fin-{rcept_no}")
    conn.execute(
        """
        INSERT INTO dart_financial_row
            (fetch_id, response_pos, fs_div, rcept_no, reprt_code, bsns_year, corp_code)
        VALUES (?, 0, 'CFS', ?, ?, ?, ?)
        """,
        (financial_fetch, rcept_no, reprt_code, bsns_year, corp_code),
    )


def test_identity_audit_records_one_deterministic_reason_per_cell(tmp_path: Path) -> None:
    l1a_path = tmp_path / "layer1a.db"
    l1a = open_layer1a(l1a_path)
    l1b = open_layer1b(tmp_path / "layer1b.db")

    # NO_FISCAL_EVIDENCE
    _company(l1a, "no-evidence", "12")
    _filing(l1a, "no-evidence", "2025", "no-1", "11012", "반기보고서 (2025.06)")

    # ACC_MT_MISMATCH, with a valid annual proof (the audit must not use acc_mt
    # as the calendar source).
    _company(l1a, "acc", "12")
    _filing(l1a, "acc", "2025", "acc-1", "11011", "사업보고서 (2025.06)")

    # CELL_INCONSISTENT: 1Q code paired with a 3Q suffix for December close.
    _company(l1a, "cell", "6")
    _filing(l1a, "cell", "2025", "cell-1", "11011", "사업보고서 (2025.12)")
    _filing(l1a, "cell", "2025", "cell-2", "11013", "분기보고서 (2025.09)")

    # API_YEAR_MISMATCH is kept separate from month/code consistency.
    _company(l1a, "api-year", "12")
    _filing(l1a, "api-year", "2024", "year-1", "11011", "사업보고서 (2025.12)")

    # RECEIPT_INVALID is a metadata defect on an otherwise provable cell.
    _company(l1a, "receipt", "12")
    _filing(l1a, "receipt", "2025", "date-1", "11011", "사업보고서 (2025.12)", "20261301")

    # FISCAL_CHANGE: annual history changed, then the next year has no annual
    # evidence and cannot be safely carried forward.
    _company(l1a, "change", "6")
    _filing(l1a, "change", "2024", "change-1", "11011", "사업보고서 (2024.12)")
    _filing(l1a, "change", "2025", "change-2", "11011", "사업보고서 (2025.06)")
    _filing(l1a, "change", "2026", "change-3", "11012", "반기보고서 (2026.12)")
    l1a.commit()

    calendar = derive_fiscal_calendar(l1b, l1a_path)
    assert calendar.target_cells == 8
    assert calendar.confirmed == 4
    result = derive_identity_audit(l1b, l1a_path)
    reasons = dict(l1b.execute(
        "SELECT reason_code, COUNT(*) FROM l1b_identity_quarantine GROUP BY reason_code"
    ).fetchall())
    assert result.target_cells == 8
    assert result.quarantined_cells == 7
    assert result.blocked_cells == 4
    assert result.warning_cells == 3
    assert set(reasons) == {
        "NO_FISCAL_EVIDENCE",
        "ACC_MT_MISMATCH",
        "CELL_INCONSISTENT",
        "API_YEAR_MISMATCH",
        "RECEIPT_INVALID",
        "FISCAL_CHANGE",
    }
    assert l1b.execute(
        "SELECT COUNT(*) FROM l1b_identity_quarantine WHERE unblock_criterion IS NULL"
    ).fetchone()[0] == 0
    assert l1b.execute(
        "SELECT COUNT(*) FROM l1b_identity_quarantine WHERE resolution_status = 'open'"
    ).fetchone()[0] == 7
    assert l1b.execute(
        """
        SELECT blocks_calculation FROM l1b_identity_quarantine
        WHERE corp_code = 'cell'
        """
    ).fetchone()[0] == 1
    assert l1b.execute(
        """
        SELECT json_extract(unblock_condition_json, '$.requires[0]')
        FROM l1b_identity_quarantine WHERE corp_code = 'cell'
        """
    ).fetchone()[0] == "cell_filings_consistent"

    first = [tuple(row) for row in l1b.execute(
        "SELECT * FROM l1b_identity_quarantine ORDER BY corp_code, bsns_year, rcept_no"
    )]
    derive_identity_audit(l1b, l1a_path)
    second = [tuple(row) for row in l1b.execute(
        "SELECT * FROM l1b_identity_quarantine ORDER BY corp_code, bsns_year, rcept_no"
    )]
    assert first == second

    # A fixed cell satisfies the same stored machine predicate and disappears
    # on the next rebuild instead of requiring a manual resolution update.
    api_condition = l1b.execute(
        """
        SELECT unblock_condition_json FROM l1b_identity_quarantine
        WHERE corp_code = 'api-year'
        """
    ).fetchone()[0]
    analysis = analyze_fiscal_calendar(l1b, l1a_path)
    api_decision = analysis.decisions[("api-year", "2024")]
    assert not evaluate_unblock_condition(api_condition, api_decision)
    l1a.execute(
        "UPDATE dart_filing SET report_nm = '사업보고서 (2024.12)' WHERE rcept_no = 'year-1'"
    )
    l1a.commit()
    fixed = analyze_fiscal_calendar(l1b, l1a_path)
    assert evaluate_unblock_condition(
        api_condition, fixed.decisions[("api-year", "2024")]
    )
    derive_fiscal_calendar(l1b, l1a_path)
    derive_identity_audit(l1b, l1a_path)
    assert l1b.execute(
        "SELECT COUNT(*) FROM l1b_identity_quarantine WHERE corp_code = 'api-year'"
    ).fetchone()[0] == 0
    l1a.close()
    l1b.close()
