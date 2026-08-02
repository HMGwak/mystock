from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from mystock.db.storage.connection import open_layer1b, open_layer2a
from mystock.domain.period import period_end, period_start
from mystock.l2a import runner
from mystock.l2a.formulas import profitability, solvency
from mystock.l2a.result import CalculationResult, canonical_decimal


def _fixture_l1b(path: Path) -> sqlite3.Connection:
    conn = open_layer1b(path)
    end = period_end("2025", "11011", 12)
    start = period_start(end, 12)
    conn.execute(
        "INSERT INTO l1b_dart_fiscal_calendar "
        "VALUES ('c1','2025',12,?,?,12,'annual_report','r',12,1)",
        (start.isoformat(), end.isoformat()),
    )
    conn.execute(
        """INSERT INTO l1b_dart_fs_bs
        (corp_code,bsns_year,reprt_code,fs_div,period_end,period_start,period_months,currency,
         total_liabilities,total_equity,source_rcept_no)
        VALUES ('c1','2025','11011','CFS',?,NULL,NULL,'KRW',50,100,'r')""",
        (end.isoformat(),),
    )
    conn.execute(
        """INSERT INTO l1b_dart_fs_is
        (corp_code,bsns_year,reprt_code,fs_div,sj_div,period_end,period_start,period_months,
         currency,net_income_parent,operating_profit,revenue,source_rcept_no)
        VALUES ('c1','2025','11011','CFS','IS',?,?,12,'KRW',30,20,100,'r')""",
        (end.isoformat(), start.isoformat()),
    )
    conn.execute(
        """INSERT INTO l1b_dart_financial_provenance
        VALUES ('c1','2025','11011','CFS',1,'2026-01-01','fixture','r','sha',200,'000','ok')"""
    )
    conn.commit()
    return conn


def test_runner_publishes_three_values_atomically_and_reruns_append_only(tmp_path: Path) -> None:
    l1b = _fixture_l1b(tmp_path / "l1b.db")
    l2a = open_layer2a(tmp_path / "l2a.db")
    try:
        first = runner.run_layer2a(l1b, l2a)
        second = runner.run_layer2a(l1b, l2a)
        assert first != second
        assert l2a.execute("SELECT COUNT(*) FROM l2_compute_run").fetchone()[0] == 2
        assert l2a.execute("SELECT COUNT(*) FROM l2_indicator_value").fetchone()[0] == 6
        assert [
            tuple(row)
            for row in l2a.execute(
                "SELECT value_text FROM l2_indicator_value "
                "WHERE indicator_code='operating_profit_margin'"
            )
        ] == [("0.2",), ("0.2",)]
        metadata = l2a.execute(
            "SELECT selected_input_fingerprint, l1b_schema_fingerprint FROM l2_compute_run LIMIT 1"
        ).fetchone()
        assert metadata[0] and metadata[1]
        assert (
            l2a.execute(
                "SELECT name FROM sqlite_temp_master WHERE name LIKE 'l2_stage_%'"
            ).fetchall()
            == []
        )
        assert l1b.execute("SELECT name FROM sqlite_master WHERE name LIKE 'l2_%'").fetchall() == []
    finally:
        l1b.close()
        l2a.close()


def test_runner_records_failed_run_without_partial_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    l1b = _fixture_l1b(tmp_path / "l1b.db")
    l2a = open_layer2a(tmp_path / "l2a.db")
    monkeypatch.setattr(
        runner,
        "probe_indicator",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    try:
        with pytest.raises(RuntimeError, match="boom"):
            runner.run_layer2a(l1b, l2a)
        assert l2a.execute("SELECT status FROM l2_compute_run").fetchone()[0] == "failed"
        assert l2a.execute("SELECT COUNT(*) FROM l2_indicator_value").fetchone()[0] == 0
        assert l2a.execute("SELECT COUNT(*) FROM l2_blocked_report").fetchone()[0] == 0
    finally:
        l1b.close()
        l2a.close()


def test_layer2a_schema_is_idempotent_for_existing_current_database(tmp_path: Path) -> None:
    path = tmp_path / "l2a.db"
    conn = open_layer2a(path)
    conn.close()
    conn = open_layer2a(path)
    try:
        names = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {"l2_compute_run", "l2_indicator_value", "l2_blocked_report"} <= names
    finally:
        conn.close()


def test_strict_decimal_text_contract() -> None:
    assert canonical_decimal("1,000.00") == "1000"
    with pytest.raises(ValueError):
        canonical_decimal(1.0)
    with pytest.raises(ValueError):
        CalculationResult("x", "c", "2025", "11011", "annual", 1.0, "ok")  # type: ignore[arg-type]


def test_input_content_change_changes_run_fingerprint(tmp_path: Path) -> None:
    l1b = _fixture_l1b(tmp_path / "l1b.db")
    l2a = open_layer2a(tmp_path / "l2a.db")
    try:
        runner.run_layer2a(l1b, l2a)
        l1b.execute("UPDATE l1b_dart_fs_is SET operating_profit=40")
        l1b.commit()
        runner.run_layer2a(l1b, l2a)
        fps = [
            row[0]
            for row in l2a.execute(
                "SELECT selected_input_fingerprint FROM l2_compute_run ORDER BY rowid"
            )
        ]
        assert fps[0] != fps[1]
    finally:
        l1b.close()
        l2a.close()


def test_same_database_path_is_rejected_before_l2_schema_creation(tmp_path: Path) -> None:
    path = tmp_path / "same.db"
    l1b = _fixture_l1b(path)
    l1b.close()
    with pytest.raises(ValueError, match="separate database"):
        runner.run_layer2a(path, path)
    check = sqlite3.connect(path)
    try:
        assert (
            check.execute("SELECT COUNT(*) FROM sqlite_master WHERE name LIKE 'l2_%'").fetchone()[0]
            == 0
        )
    finally:
        check.close()


def test_incompatible_existing_l2_schema_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "broken-l2a.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE l2_compute_run (run_id TEXT PRIMARY KEY)")
    conn.commit()
    conn.close()
    with pytest.raises(RuntimeError, match="incompatible"):
        open_layer2a(path)


def test_blocked_snapshot_is_published_without_formula_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    l1b = _fixture_l1b(tmp_path / "l1b.db")
    l2a = open_layer2a(tmp_path / "l2a.db")
    l1b.execute("PRAGMA foreign_keys=OFF")
    l1b.execute("DELETE FROM l1b_dart_fiscal_calendar")
    l1b.commit()
    monkeypatch.setattr(
        profitability,
        "calculate_operating_profit_margin",
        lambda **_: pytest.fail("formula called"),
    )
    monkeypatch.setattr(
        profitability, "calculate_return_on_equity", lambda **_: pytest.fail("formula called")
    )
    monkeypatch.setattr(
        solvency, "calculate_debt_to_equity_ratio", lambda **_: pytest.fail("formula called")
    )
    try:
        runner.run_layer2a(l1b, l2a)
        assert l2a.execute("SELECT COUNT(*) FROM l2_indicator_value").fetchone()[0] == 0
        assert l2a.execute("SELECT COUNT(*) FROM l2_blocked_report").fetchone()[0] == 3
    finally:
        l1b.close()
        l2a.close()
