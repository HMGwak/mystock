import json
import sqlite3
from pathlib import Path

from mystock.l1b.fiscal_calendar import derive_fiscal_calendar
from mystock.l1b.identity_audit import derive_identity_audit
from mystock.manage.connection import open_layer1a, open_layer1b


def _fetch(conn: sqlite3.Connection, key: str) -> int:
    return int(
        conn.execute(
            "INSERT INTO fetch (source, endpoint, params_json, fetched_at, row_count) "
            "VALUES ('dart', 'fixture', ?, '2026-01-01', 1) RETURNING id",
            (json.dumps({"key": key}),),
        ).fetchone()[0]
    )


def _report(conn: sqlite3.Connection, receipt: str, code: str, name: str) -> None:
    conn.execute(
        "INSERT INTO dart_filing "
        "(fetch_id, rcept_no, corp_code, report_nm, rcept_dt) VALUES (?, ?, 'c1', ?, '20260301')",
        (_fetch(conn, f"filing-{receipt}"), receipt, name),
    )
    conn.execute(
        "INSERT INTO dart_financial_row "
        "(fetch_id, response_pos, fs_div, rcept_no, reprt_code, bsns_year, corp_code,"
        " account_pk) "
        "VALUES (?, 0, 'CFS', ?, ?, 'metadata', 'c1',"
        " (SELECT account_pk FROM dart_account LIMIT 1))",
        (_fetch(conn, f"financial-{receipt}"), receipt, code),
    )


def test_audit_materializes_unresolved_report_history_deterministically(tmp_path: Path) -> None:
    source_path = tmp_path / "layer1a.db"
    source = open_layer1a(source_path)
    source.execute(
        "INSERT INTO dart_account (account_id, account_nm, account_detail)"
        " VALUES ('ifrs-full_Assets', '자산총계', '')"
    )
    target = open_layer1b(tmp_path / "layer1b.db")
    _report(source, "no-proof", "11012", "반기보고서 (2024.06)")
    _report(source, "annual", "11011", "사업보고서 (2025.12)")
    _report(source, "bad-quarter", "11013", "분기보고서 (2025.09)")
    source.commit()
    derive_fiscal_calendar(target, source_path)
    first_result = derive_identity_audit(target, source_path)
    first = [
        tuple(row)
        for row in target.execute(
            "SELECT * FROM identity_quarantine ORDER BY corp_code, dart_bsns_year, rcept_no"
        )
    ]
    second_result = derive_identity_audit(target, source_path)
    second = [
        tuple(row)
        for row in target.execute(
            "SELECT * FROM identity_quarantine ORDER BY corp_code, dart_bsns_year, rcept_no"
        )
    ]
    assert first_result.quarantined_cells == second_result.quarantined_cells == 2
    assert first == second
    assert dict(
        target.execute(
            "SELECT reason_code, COUNT(*) FROM identity_quarantine GROUP BY reason_code"
        )
    ) == {"conflicting_evidence": 1, "no_annual_evidence": 1}
    assert target.execute(
        "SELECT COUNT(*) FROM fiscal_period WHERE identity_status = 'unresolved'"
    ).fetchone()[0] == 2
    assert target.execute(
        "SELECT COUNT(*) FROM identity_quarantine WHERE blocks_calculation = 1"
    ).fetchone()[0] == 2
    source.close()
    target.close()
