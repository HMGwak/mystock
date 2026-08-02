import hashlib
import json
import sqlite3
from pathlib import Path

from mystock.db.derive.fiscal_calendar import analyze_fiscal_calendar, derive_fiscal_calendar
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
    fetch_id = _fetch(conn, "list.json", rcept_no)
    conn.execute(
        """
        INSERT INTO dart_filing
            (fetch_id, rcept_no, corp_code, report_nm, rcept_dt)
        VALUES (?, ?, ?, ?, ?)
        """,
        (fetch_id, rcept_no, corp_code, report_nm, rcept_dt),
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


def _setup(tmp_path: Path, corp_code: str = "c1", acc_mt: str = "12"):
    l1a_path = tmp_path / "layer1a.db"
    l1a = open_layer1a(l1a_path)
    l1b = open_layer1b(tmp_path / "layer1b.db")
    _company(l1a, corp_code, acc_mt)
    return l1a, l1b, l1a_path


def _close(l1a: sqlite3.Connection, l1b: sqlite3.Connection) -> None:
    l1a.close()
    l1b.close()


def test_annual_report_requires_all_filings_to_be_consistent(tmp_path: Path) -> None:
    l1a, l1b, path = _setup(tmp_path)
    _filing(l1a, "c1", "2024", "a", "11011", "사업보고서 (2024.12)")
    _filing(l1a, "c1", "2024", "q", "11013", "분기보고서 (2024.09)")
    l1a.commit()

    result = derive_fiscal_calendar(l1b, path)
    assert result.target_cells == 1
    assert result.confirmed == 0
    assert l1b.execute("SELECT COUNT(*) FROM l1b_dart_fiscal_calendar").fetchone()[0] == 0
    _close(l1a, l1b)


def test_suffix_year_mismatch_is_not_adopted(tmp_path: Path) -> None:
    l1a, l1b, path = _setup(tmp_path)
    _filing(l1a, "c1", "2024", "wrong-year", "11011", "사업보고서 (2025.12)")
    l1a.commit()

    result = derive_fiscal_calendar(l1b, path)
    decision = analyze_fiscal_calendar(l1b, path).decisions[("c1", "2024")]
    assert result.confirmed == 0
    assert decision.reason_code == "API_YEAR_MISMATCH"
    _close(l1a, l1b)


def test_carried_forward_requires_current_cell_validation(tmp_path: Path) -> None:
    l1a, l1b, path = _setup(tmp_path, acc_mt="11")
    _filing(l1a, "c1", "2025", "a", "11011", "사업보고서 (2025.11)")
    _filing(l1a, "c1", "2026", "h", "11012", "반기보고서 (2026.02)")
    l1a.commit()

    result = derive_fiscal_calendar(l1b, path)
    assert result.confirmed == 1
    assert result.carried_forward == 0
    assert l1b.execute(
        "SELECT source FROM l1b_dart_fiscal_calendar"
    ).fetchone()[0] == "annual_report"
    _close(l1a, l1b)


def test_carried_forward_success_and_transition_period(tmp_path: Path) -> None:
    l1a, l1b, path = _setup(tmp_path, acc_mt="12")
    _filing(l1a, "c1", "2024", "a", "11011", "사업보고서 (2024.12)")
    _filing(l1a, "c1", "2025", "h", "11012", "반기보고서 (2025.06)")
    _filing(l1a, "c1", "2025", "q", "11013", "분기보고서 (2025.03)")
    l1a.commit()

    result = derive_fiscal_calendar(l1b, path)
    assert result.confirmed == 2
    row = l1b.execute(
        """
        SELECT source, period_start, period_end, period_months, verified_filings
        FROM l1b_dart_fiscal_calendar WHERE bsns_year = '2025'
        """
    ).fetchone()
    assert tuple(row) == ("carried_forward", "2025-01-01", "2025-12-31", 12, 2)

    # A proven month change makes a short annual period, not a hard-coded 12m.
    _filing(l1a, "c1", "2026", "change", "11011", "사업보고서 (2026.06)")
    l1a.commit()
    result = derive_fiscal_calendar(l1b, path)
    assert result.confirmed == 3
    row = l1b.execute(
        "SELECT period_start, period_end, period_months FROM l1b_dart_fiscal_calendar"
        " WHERE bsns_year = '2026'"
    ).fetchone()
    assert tuple(row) == ("2026-01-01", "2026-06-30", 6)
    _close(l1a, l1b)


def test_carried_forward_does_not_skip_blocked_fiscal_change_year(
    tmp_path: Path,
) -> None:
    l1a, l1b, path = _setup(tmp_path, acc_mt="12")
    _filing(l1a, "c1", "2023", "a23", "11011", "사업보고서 (2023.12)")
    _filing(l1a, "c1", "2024", "a24-jun", "11011", "사업보고서 (2024.06)")
    _filing(l1a, "c1", "2024", "a24-dec", "11011", "사업보고서 (2024.12)")
    _filing(l1a, "c1", "2025", "h25", "11012", "반기보고서 (2025.06)")
    l1a.commit()

    result = derive_fiscal_calendar(l1b, path)
    analysis = analyze_fiscal_calendar(l1b, path)
    assert result.confirmed == 1
    assert l1b.execute(
        "SELECT COUNT(*) FROM l1b_dart_fiscal_calendar WHERE bsns_year = '2025'"
    ).fetchone()[0] == 0
    assert analysis.decisions[("c1", "2024")].reason_code == "FISCAL_CHANGE"
    assert analysis.decisions[("c1", "2025")].reason_code == "NO_FISCAL_EVIDENCE"
    _close(l1a, l1b)


def test_carried_forward_does_not_skip_blocked_inconsistent_year(
    tmp_path: Path,
) -> None:
    l1a, l1b, path = _setup(tmp_path, acc_mt="12")
    _filing(l1a, "c1", "2023", "a23", "11011", "사업보고서 (2023.12)")
    _filing(l1a, "c1", "2024", "a24", "11011", "사업보고서 (2024.06)")
    _filing(l1a, "c1", "2024", "q24", "11013", "분기보고서 (2024.03)")
    _filing(l1a, "c1", "2025", "h25", "11012", "반기보고서 (2025.06)")
    l1a.commit()

    result = derive_fiscal_calendar(l1b, path)
    analysis = analyze_fiscal_calendar(l1b, path)
    assert result.confirmed == 1
    assert l1b.execute(
        "SELECT COUNT(*) FROM l1b_dart_fiscal_calendar WHERE bsns_year = '2025'"
    ).fetchone()[0] == 0
    assert analysis.decisions[("c1", "2024")].reason_code == "CELL_INCONSISTENT"
    assert analysis.decisions[("c1", "2025")].reason_code == "NO_FISCAL_EVIDENCE"
    _close(l1a, l1b)


def test_missing_intermediate_year_does_not_expand_period(tmp_path: Path) -> None:
    l1a, l1b, path = _setup(tmp_path)
    _filing(l1a, "c1", "2023", "a", "11011", "사업보고서 (2023.12)")
    _filing(l1a, "c1", "2025", "b", "11011", "사업보고서 (2025.12)")
    l1a.commit()

    result = derive_fiscal_calendar(l1b, path)
    assert result.confirmed == 2
    row = l1b.execute(
        "SELECT period_start, period_end, period_months FROM l1b_dart_fiscal_calendar"
        " WHERE bsns_year = '2025'"
    ).fetchone()
    assert tuple(row) == ("2025-01-01", "2025-12-31", 12)
    _close(l1a, l1b)


def test_carried_forward_rejects_fiscal_history_and_acc_mt(tmp_path: Path) -> None:
    l1a, l1b, path = _setup(tmp_path, acc_mt="6")
    _filing(l1a, "c1", "2024", "a", "11011", "사업보고서 (2024.12)")
    _filing(l1a, "c1", "2025", "change", "11011", "사업보고서 (2025.06)")
    _filing(l1a, "c1", "2026", "h", "11012", "반기보고서 (2026.12)")
    l1a.commit()

    result = derive_fiscal_calendar(l1b, path)
    assert result.confirmed == 2
    assert l1b.execute(
        "SELECT COUNT(*) FROM l1b_dart_fiscal_calendar WHERE bsns_year = '2026'"
    ).fetchone()[0] == 0

    # Separate company: the carried month is proven, but acc_mt is not.
    _company(l1a, "c2", "6")
    _filing(l1a, "c2", "2024", "c2-a", "11011", "사업보고서 (2024.12)")
    _filing(l1a, "c2", "2025", "c2-h", "11012", "반기보고서 (2025.06)")
    l1a.commit()
    result = derive_fiscal_calendar(l1b, path)
    assert result.confirmed == 3
    assert l1b.execute(
        "SELECT COUNT(*) FROM l1b_dart_fiscal_calendar WHERE corp_code = 'c2'"
    ).fetchone()[0] == 1
    _close(l1a, l1b)


def test_calendar_rerun_is_deterministic(tmp_path: Path) -> None:
    l1a, l1b, path = _setup(tmp_path)
    _filing(l1a, "c1", "2024", "a", "11011", "사업보고서 (2024.12)")
    _filing(l1a, "c1", "2025", "h", "11012", "반기보고서 (2025.06)")
    l1a.commit()

    derive_fiscal_calendar(l1b, path)
    first = [tuple(row) for row in l1b.execute(
        "SELECT * FROM l1b_dart_fiscal_calendar ORDER BY corp_code, bsns_year"
    )]
    first_hash = hashlib.sha256(repr(first).encode()).hexdigest()
    derive_fiscal_calendar(l1b, path)
    second = [tuple(row) for row in l1b.execute(
        "SELECT * FROM l1b_dart_fiscal_calendar ORDER BY corp_code, bsns_year"
    )]
    second_hash = hashlib.sha256(repr(second).encode()).hexdigest()
    assert first == second
    assert first_hash == second_hash
    _close(l1a, l1b)
