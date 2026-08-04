import json
import sqlite3
from pathlib import Path

from mystock.l1b.fiscal_calendar import derive_fiscal_calendar
from mystock.manage.connection import open_layer1a, open_layer1b


def _fetch(conn: sqlite3.Connection, endpoint: str, key: str) -> int:
    row = conn.execute(
        "INSERT INTO fetch (source, endpoint, params_json, fetched_at, row_count) "
        "VALUES ('dart', ?, ?, '2026-01-01T00:00:00+00:00', 1) RETURNING id",
        (endpoint, json.dumps({"key": key})),
    ).fetchone()
    return int(row[0])


def _company(conn: sqlite3.Connection, corp_code: str, acc_mt: str) -> None:
    conn.execute(
        "INSERT INTO dart_company (fetch_id, corp_code, acc_mt) VALUES (?, ?, ?)",
        (_fetch(conn, "company.json", corp_code), corp_code, acc_mt),
    )


def _filing(
    conn: sqlite3.Connection,
    corp_code: str,
    year: str,
    receipt: str,
    code: str,
    name: str,
    receipt_date: str = "20260331",
) -> None:
    conn.execute(
        "INSERT INTO dart_filing "
        "(fetch_id, rcept_no, corp_code, report_nm, rcept_dt) VALUES (?, ?, ?, ?, ?)",
        (_fetch(conn, "list.json", receipt), receipt, corp_code, name, receipt_date),
    )
    conn.execute(
        "INSERT INTO dart_financial_row "
        "(fetch_id, response_pos, fs_div, rcept_no, reprt_code, bsns_year, corp_code,"
        " account_pk) "
        "VALUES (?, 0, 'CFS', ?, ?, ?, ?, (SELECT account_pk FROM dart_account LIMIT 1))",
        (_fetch(conn, "fnltt.json", receipt), receipt, code, year, corp_code),
    )


def _databases(
    tmp_path: Path, acc_mt: str = "12"
) -> tuple[sqlite3.Connection, sqlite3.Connection, Path]:
    source_path = tmp_path / "layer1a.db"
    source = open_layer1a(source_path)
    source.execute(
        "INSERT INTO dart_account (account_id, account_nm, account_detail)"
        " VALUES ('ifrs-full_Assets', '자산총계', '')"
    )
    target = open_layer1b(tmp_path / "layer1b.db")
    _company(source, "c1", acc_mt)
    return source, target, source_path


def _rows(conn: sqlite3.Connection) -> list[tuple[object, ...]]:
    return [
        tuple(row)
        for row in conn.execute(
            "SELECT * FROM fiscal_period ORDER BY corp_code, period_end, reprt_code"
        )
    ]


def test_direct_annual_evidence_covers_december_and_non_december_fye(tmp_path: Path) -> None:
    source, target, source_path = _databases(tmp_path)
    _filing(source, "dec-corp", "wrong", "dec", "11011", "사업보고서 (2024.12)")
    _filing(source, "c1", "wrong", "mar", "11011", "사업보고서 (2026.03)")
    _filing(source, "c1", "wrong", "q3", "11014", "분기보고서 (2025.12)")
    source.commit()
    result = derive_fiscal_calendar(target, source_path)
    assert (result.confirmed, result.annual_report, result.carried_forward) == (3, 3, 0)
    annual = target.execute(
        "SELECT fiscal_year, fiscal_quarter, source, evidence_json FROM fiscal_period "
        "WHERE period_end = '2026-03-31'"
    ).fetchone()
    assert tuple(annual[:3]) == (2026, 4, "annual_report")
    assert json.loads(annual[3]) == {
        "classification_rcept_no": "mar",
        "prior_proven_fye": None,
        "rcept_no": "mar",
        "report_nm": "사업보고서 (2026.03)",
        "suffix_month": "03",
        "suffix_year": "2026",
        "unresolved_reason": None,
    }
    quarter = target.execute(
        "SELECT period_start, period_months, fiscal_year, fiscal_quarter, fiscal_year_end "
        "FROM fiscal_period WHERE period_end = '2025-12-31'"
    ).fetchone()
    assert tuple(quarter) == ("2025-04-01", 9, 2026, 3, "2026-03-31")
    source.close()
    target.close()


def test_immediate_prior_carry_and_old_prior_gap(tmp_path: Path) -> None:
    source, target, source_path = _databases(tmp_path)
    _filing(source, "c1", "2024", "annual", "11011", "사업보고서 (2024.12)")
    _filing(source, "c1", "2025", "half", "11012", "반기보고서 (2025.06)")
    _filing(source, "c1", "2026", "late", "11012", "반기보고서 (2026.06)")
    source.commit()
    result = derive_fiscal_calendar(target, source_path)
    assert (result.confirmed, result.carried_forward, result.unresolved) == (2, 1, 1)
    carried = target.execute(
        "SELECT source, fiscal_year_end, evidence_json FROM fiscal_period "
        "WHERE period_end = '2025-06-30'"
    ).fetchone()
    assert tuple(carried[:2]) == ("carried_forward", "2025-12-31")
    assert json.loads(carried[2])["prior_proven_fye"] == "2024-12-31"
    unresolved = target.execute(
        "SELECT identity_status, source, period_start, evidence_json FROM fiscal_period "
        "WHERE period_end = '2026-06-30'"
    ).fetchone()
    assert tuple(unresolved[:3]) == ("unresolved", None, None)
    assert json.loads(unresolved[3])["unresolved_reason"] == "prior_fye_gap"
    source.close()
    target.close()


def test_transition_span_preserves_actual_months(tmp_path: Path) -> None:
    source, target, source_path = _databases(tmp_path)
    _filing(source, "c1", "2024", "a24", "11011", "사업보고서 (2024.12)")
    _filing(source, "c1", "2025", "a25", "11011", "사업보고서 (2025.06)")
    source.commit()
    derive_fiscal_calendar(target, source_path)
    row = target.execute(
        "SELECT period_start, period_months, is_transition_period, identity_status "
        "FROM fiscal_period WHERE period_end = '2025-06-30'"
    ).fetchone()
    assert tuple(row) == ("2025-01-01", 6, 1, "resolved")
    source.close()
    target.close()


def test_conflicting_report_code_is_unresolved_but_retained(tmp_path: Path) -> None:
    source, target, source_path = _databases(tmp_path)
    _filing(source, "c1", "2025", "annual", "11011", "사업보고서 (2025.12)")
    _filing(source, "c1", "2025", "bad-q1", "11013", "분기보고서 (2025.09)")
    source.commit()
    result = derive_fiscal_calendar(target, source_path)
    assert result.unresolved == 1
    row = target.execute(
        "SELECT identity_status, fiscal_year, evidence_json FROM fiscal_period "
        "WHERE period_end = '2025-09-30'"
    ).fetchone()
    assert tuple(row[:2]) == ("unresolved", None)
    assert json.loads(row[2])["unresolved_reason"] == "conflicting_evidence"
    source.close()
    target.close()


def test_corrected_annual_duplicate_does_not_change_classification(tmp_path: Path) -> None:
    source, target, source_path = _databases(tmp_path)
    _filing(
        source, "c1", "2024", "20250301000001", "11011",
        "사업보고서 (2024.12)", "20250301",
    )
    _filing(
        source, "c1", "1900", "20250302000002", "11011",
        "[기재정정] 사업보고서 (2024.12)", "20250302",
    )
    source.commit()
    derive_fiscal_calendar(target, source_path)
    assert len(_rows(target)) == 1
    evidence = json.loads(target.execute("SELECT evidence_json FROM fiscal_period").fetchone()[0])
    assert evidence["rcept_no"] == "20250302000002"
    assert evidence["classification_rcept_no"] == "20250302000002"
    source.close()
    target.close()


def test_acc_mt_disagreement_produces_identical_output_and_preserves_source(tmp_path: Path) -> None:
    outputs: list[list[tuple[object, ...]]] = []
    for directory, acc_mt in (("dec", "12"), ("march", "03")):
        source, target, source_path = _databases(tmp_path / directory, acc_mt)
        _filing(source, "c1", "nonsense", "annual", "11011", "사업보고서 (2025.12)")
        _filing(source, "c1", "nonsense", "quarter", "11013", "분기보고서 (2025.03)")
        source.commit()
        source.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        before = source_path.read_bytes()
        derive_fiscal_calendar(target, source_path)
        outputs.append(_rows(target))
        assert source_path.read_bytes() == before
        source.close()
        target.close()
    assert outputs[0] == outputs[1]
