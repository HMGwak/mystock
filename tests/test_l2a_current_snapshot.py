"""Read-only L1b loading and atomic current-snapshot reconciliation."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from mystock.l2a import runner
from mystock.l2a.loader import load_l1b_snapshot
from mystock.l2a.runner import L2aRunError, build_layer2a_candidate, run_layer2a_paths
from mystock.manage import connection
from mystock.manage.connection import (
    connect_layer1b_readonly,
    open_layer1b,
)


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_l1b(path: Path, *, is_currency: str = "KRW", bs_currency: str = "KRW") -> None:
    conn = open_layer1b(path)
    conn.execute(
        """
        INSERT INTO fiscal_period VALUES
        ('c1','2025-12-31','11011','2025','2025-01-01',12,2025,4,
         '2025-12-31',0,'resolved','annual_report','{}')
        """
    )
    conn.execute(
        """
        INSERT INTO fs_bs (
            corp_code,period_end,reprt_code,dart_bsns_year,fs_div,currency,
            total_liabilities,total_equity,source_rcept_no
        ) VALUES ('c1','2025-12-31','11011','2025','CFS',?,80,20,'r1')
        """,
        (bs_currency,),
    )
    conn.execute(
        """
        INSERT INTO fs_is (
            corp_code,period_end,reprt_code,dart_bsns_year,fs_div,sj_div,
            period_start,period_months,currency,net_income_parent,
            operating_profit,revenue,source_rcept_no
        ) VALUES (
            'c1','2025-12-31','11011','2025','CFS','IS',
            '2025-01-01',12,?,5,10,100,'r1'
        )
        """,
        (is_currency,),
    )
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()


def _rows(path: Path) -> list[tuple[object, ...]]:
    conn = sqlite3.connect(path)
    tables = [
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name"
        )
    ]
    rows: list[tuple[object, ...]] = []
    for table in tables:
        sql = (
            "SELECT corp_code, period_end, reprt_code, value_text, status, "
            f"reason_code, unit, formula_inputs_json FROM [{table}]"
        )
        for row in conn.execute(sql):
            rows.append((row[0], row[1], row[2], table, row[3], row[4], row[5], row[6], row[7]))
    conn.close()
    rows.sort(key=lambda item: (str(item[0]), str(item[1]), str(item[2]), str(item[3])))
    return rows

def _pinned_map(tmp_path: Path) -> Path:
    """Return a map pinned to the original three indicators for behavior tests."""
    shipped = Path(__file__).parents[1] / "mystock" / "reference" / "indicator_map.json"
    payload = json.loads(shipped.read_text(encoding="utf-8"))
    payload["indicators"] = payload["indicators"][:3]
    path = tmp_path / "pinned_indicator_map.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_missing_and_incompatible_l1b_fail_before_l2_write(tmp_path: Path) -> None:
    missing = tmp_path / "missing.db"
    target = tmp_path / "layer2a.db"

    with pytest.raises(L2aRunError, match="l1b_missing"):
        run_layer2a_paths(missing, target)
    assert not missing.exists()
    assert not target.exists()

    old = tmp_path / "old.db"
    conn = sqlite3.connect(old)
    conn.execute("CREATE TABLE legacy_fs_bs (corp_code TEXT)")
    conn.commit()
    conn.close()
    before = _hash(old)

    with pytest.raises(L2aRunError, match="l1b_incompatible"):
        run_layer2a_paths(old, target)
    assert _hash(old) == before
    assert not target.exists()


def test_same_physical_l1b_l2a_path_is_rejected(tmp_path: Path) -> None:
    source = tmp_path / "same.db"
    _make_l1b(source)
    before = _hash(source)

    with pytest.raises(L2aRunError, match="same_database_path"):
        run_layer2a_paths(source, source)

    assert _hash(source) == before


def test_initial_run_and_identical_rerun_preserve_l1b_bytes(tmp_path: Path) -> None:
    source = tmp_path / "layer1b.db"
    target = tmp_path / "layer2a.db"
    _make_l1b(source)
    before = _hash(source)
    pinned = _pinned_map(tmp_path)

    first = run_layer2a_paths(source, target, indicator_map_path=pinned)
    second = run_layer2a_paths(source, target, indicator_map_path=pinned)

    assert (first.inserted, first.updated, first.unchanged, first.deleted) == (3, 0, 0, 0)
    assert (second.inserted, second.updated, second.unchanged, second.deleted) == (0, 0, 3, 0)
    assert first.status_counts == {"ok": 3}
    assert _hash(source) == before
    assert {row[3] for row in _rows(target)} == {
        "DE_debt_to_equity_ratio",
        "OPM_operating_profit_margin",
        "ROE_return_on_ending_equity",
    }


def test_changed_inputs_update_even_when_output_is_same(tmp_path: Path) -> None:
    source = tmp_path / "layer1b.db"
    target = tmp_path / "layer2a.db"
    _make_l1b(source)
    pinned = _pinned_map(tmp_path)
    run_layer2a_paths(source, target, indicator_map_path=pinned)

    conn = sqlite3.connect(source)
    conn.execute(
        "UPDATE fs_is SET operating_profit=20,revenue=200 "
        "WHERE corp_code='c1' AND period_end='2025-12-31' AND reprt_code='11011'"
    )
    conn.commit()
    conn.close()

    result = run_layer2a_paths(source, target, indicator_map_path=pinned)
    margin = next(row for row in _rows(target) if row[3] == "OPM_operating_profit_margin")

    assert (result.inserted, result.updated, result.unchanged, result.deleted) == (0, 1, 2, 0)
    assert margin[4] == "10"
    assert json.loads(str(margin[8])) == {
        "operating_profit": {"unit": "KRW", "value": "20"},
        "revenue": {"unit": "KRW", "value": "200"},
    }


def test_missing_mixed_and_unproven_inputs_are_rows_not_run_failures(tmp_path: Path) -> None:
    source = tmp_path / "layer1b.db"
    target = tmp_path / "layer2a.db"
    _make_l1b(source, is_currency="USD", bs_currency="KRW")
    pinned = _pinned_map(tmp_path)

    mixed = run_layer2a_paths(source, target, indicator_map_path=pinned)
    mixed_rows = {row[3]: row for row in _rows(target)}
    assert mixed.status_counts == {"invalid_input": 1, "ok": 2}
    assert mixed_rows["ROE_return_on_ending_equity"][5:8] == (
        "invalid_input",
        "unit_mismatch",
        "%",
    )

    conn = sqlite3.connect(source)
    conn.execute("UPDATE fs_is SET currency='KRW',period_months=9")
    conn.commit()
    conn.close()
    unproven = run_layer2a_paths(source, target, indicator_map_path=pinned)
    unproven_rows = {row[3]: row for row in _rows(target)}
    assert unproven.status_counts == {"not_applicable": 1, "ok": 2}
    assert unproven_rows["ROE_return_on_ending_equity"][5:7] == (
        "not_applicable",
        "annual_period_unproven",
    )

    conn = sqlite3.connect(source)
    conn.execute("DELETE FROM fs_is")
    conn.commit()
    conn.close()
    missing = run_layer2a_paths(source, target, indicator_map_path=pinned)
    missing_rows = {row[3]: row for row in _rows(target)}
    assert missing.status_counts == {"missing": 2, "ok": 1}
    assert json.loads(str(missing_rows["OPM_operating_profit_margin"][8])) == {
        "operating_profit": {"unit": "KRW", "value": None},
        "revenue": {"unit": "KRW", "value": None},
    }


def test_mixed_units_win_over_missing_formula_input(tmp_path: Path) -> None:
    source = tmp_path / "layer1b.db"
    target = tmp_path / "layer2a.db"
    _make_l1b(source, is_currency="USD", bs_currency="KRW")
    pinned = _pinned_map(tmp_path)
    conn = sqlite3.connect(source)
    conn.execute("UPDATE fs_is SET net_income_parent=NULL")
    conn.commit()
    conn.close()

    result = run_layer2a_paths(source, target, indicator_map_path=pinned)
    rows = {row[3]: row for row in _rows(target)}

    assert result.status_counts == {"invalid_input": 1, "ok": 2}
    assert rows["ROE_return_on_ending_equity"][5:7] == (
        "invalid_input",
        "unit_mismatch",
    )


def test_removed_report_and_indicator_delete_stale_rows(tmp_path: Path) -> None:
    source = tmp_path / "layer1b.db"
    target = tmp_path / "layer2a.db"
    _make_l1b(source)
    pinned = _pinned_map(tmp_path)
    run_layer2a_paths(source, target, indicator_map_path=pinned)

    payload = json.loads(pinned.read_text(encoding="utf-8"))
    payload["indicators"] = payload["indicators"][:2]
    reduced = tmp_path / "reduced.json"
    reduced.write_text(json.dumps(payload), encoding="utf-8")
    removed_indicator = run_layer2a_paths(source, target, indicator_map_path=reduced)
    assert removed_indicator.deleted == 1
    assert len(_rows(target)) == 2

    conn = sqlite3.connect(source)
    conn.execute("DELETE FROM fs_is")
    conn.execute("DELETE FROM fs_bs")
    conn.execute("DELETE FROM fiscal_period")
    conn.commit()
    conn.close()
    removed_report = run_layer2a_paths(source, target, indicator_map_path=reduced)
    assert removed_report.deleted == 2
    assert _rows(target) == []


def test_sqlite_failure_rolls_back_prior_snapshot(tmp_path: Path) -> None:
    source = tmp_path / "layer1b.db"
    target = tmp_path / "layer2a.db"
    _make_l1b(source)
    run_layer2a_paths(source, target)
    before = _rows(target)

    conn = sqlite3.connect(source)
    conn.execute("UPDATE fs_is SET revenue=200")
    conn.commit()
    conn.close()
    conn = sqlite3.connect(target)
    conn.execute(
        """
        CREATE TRIGGER reject_update BEFORE UPDATE ON "OPM_operating_profit_margin"
        BEGIN SELECT RAISE(ABORT, 'injected failure'); END
        """
    )
    conn.commit()
    conn.close()

    with pytest.raises(sqlite3.IntegrityError, match="injected failure"):
        run_layer2a_paths(source, target)

    assert _rows(target) == before


def test_readonly_snapshot_sees_committed_wal_content(tmp_path: Path) -> None:
    source = tmp_path / "layer1b.db"
    target = tmp_path / "layer2a.db"
    _make_l1b(source)
    writer = sqlite3.connect(source)
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute("UPDATE fs_is SET operating_profit=20")
    writer.commit()
    assert Path(f"{source}-wal").exists()
    try:
        run_layer2a_paths(source, target)
    finally:
        writer.close()

    rows = {row[3]: row for row in _rows(target)}
    assert rows["OPM_operating_profit_margin"][4] == "20"


def test_readonly_snapshot_does_not_create_missing_l1b_sidecars(tmp_path: Path) -> None:
    source = tmp_path / "layer1b.db"
    target = tmp_path / "layer2a.db"
    _make_l1b(source)
    assert not Path(f"{source}-wal").exists()
    assert not Path(f"{source}-shm").exists()

    run_layer2a_paths(source, target)

    assert not Path(f"{source}-wal").exists()
    assert not Path(f"{source}-shm").exists()


def test_readonly_snapshot_retries_when_wal_appears_during_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "layer1b.db"
    target = tmp_path / "layer2a.db"
    _make_l1b(source)
    real_connect = connection.sqlite3.connect
    writers: list[sqlite3.Connection] = []
    injected = False

    def racing_connect(
        database: str | bytes | Path,
        *,
        uri: bool = False,
    ) -> sqlite3.Connection:
        nonlocal injected
        if not injected and "immutable=1" in str(database):
            injected = True
            writer = real_connect(source)
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("UPDATE fs_is SET operating_profit=20")
            writer.commit()
            writers.append(writer)
        return real_connect(database, uri=uri)

    monkeypatch.setattr(connection.sqlite3, "connect", racing_connect)
    try:
        run_layer2a_paths(source, target)
    finally:
        for writer in writers:
            writer.close()

    rows = {row[3]: row for row in _rows(target)}
    assert rows["OPM_operating_profit_margin"][4] == "20"


def test_existing_l2a_requires_exact_types_and_constraints(tmp_path: Path) -> None:
    source = tmp_path / "layer1b.db"
    target = tmp_path / "layer2a.db"
    _make_l1b(source)
    conn = sqlite3.connect(target)
    conn.execute(
        """
        CREATE TABLE "DE_debt_to_equity_ratio" (
            corp_code INTEGER,
            period_end TEXT,
            reprt_code TEXT,
            value_text TEXT,
            status TEXT,
            reason_code TEXT,
            unit TEXT,
            formula_inputs_json TEXT,
            PRIMARY KEY (corp_code, period_end, reprt_code)
        )
        """
    )
    conn.commit()
    conn.close()
    before = _hash(target)

    with pytest.raises(RuntimeError, match="layer2a schema is incompatible"):
        run_layer2a_paths(source, target)

    assert _hash(target) == before


def test_l2a_candidate_cannot_follow_reserved_target_symlink_swap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "layer1b.next.db"
    target = tmp_path / "layer2a.next.db"
    live = tmp_path / "layer2a.db"
    _make_l1b(source)
    pinned = _pinned_map(tmp_path)
    run_layer2a_paths(source, live, indicator_map_path=pinned)
    before = _hash(live)
    load_values = runner._load_values

    def load_then_swap(
        source_path: Path,
        target_path: Path,
        indicator_map_path: Path | str,
    ) -> tuple[object, ...]:
        values = load_values(source_path, target_path, indicator_map_path)
        target.unlink()
        target.symlink_to(live)
        return values

    monkeypatch.setattr(runner, "_load_values", load_then_swap)

    result = build_layer2a_candidate(source, target, indicator_map_path=pinned)

    assert result.inserted == 3
    assert not target.is_symlink()
    assert _hash(live) == before


def test_loader_resolves_prior_year_and_period_end_market_cap(tmp_path: Path) -> None:
    source = tmp_path / "layer1b.db"
    conn = open_layer1b(source)
    conn.execute(
        """
        INSERT INTO corp VALUES ('c1','005930','테스트','Y',12,'00000')
        """
    )
    for period_end, year, equity in (("2024-12-31", "2024", 60), ("2025-12-31", "2025", 100)):
        conn.execute(
            """
            INSERT INTO fiscal_period VALUES
            (?,?,'11011',?,?,12,?,4,?,0,'resolved','annual_report','{}')
            """,
            ("c1", period_end, year, f"{year}-01-01", int(year), period_end),
        )
        conn.execute(
            """
            INSERT INTO fs_bs (
                corp_code,period_end,reprt_code,dart_bsns_year,fs_div,currency,
                total_liabilities,total_equity,total_assets,source_rcept_no
            ) VALUES ('c1',?,'11011',?,'CFS','KRW',80,?,?,'r1')
            """,
            (period_end, year, equity, equity * 3),
        )
        conn.execute(
            """
            INSERT INTO fs_is (
                corp_code,period_end,reprt_code,dart_bsns_year,fs_div,sj_div,
                period_start,period_months,currency,net_income_parent,
                operating_profit,revenue,source_rcept_no
            ) VALUES ('c1',?,'11011',?,'CFS','IS',?,12,'KRW',10,20,200,'r1')
            """,
            (period_end, year, f"{year}-01-01"),
        )
    conn.execute(
        """
        INSERT INTO market_cap_daily VALUES
        ('005930','2025-12-30',1000,NULL,1000,0,'[]')
        """
    )
    conn.commit()
    conn.close()

    snapshot = load_l1b_snapshot(connect_layer1b_readonly(source))
    current = next(r for r in snapshot.reports if r.period_end == "2025-12-31")
    oldest = next(r for r in snapshot.reports if r.period_end == "2024-12-31")

    assert current.prior_statements["fs_bs"]["total_equity"] == 60
    assert oldest.prior_statements == {}
    assert current.market_cap['total_market_cap'] == 1000

def test_annual_only_indicators_skip_interim_reports(tmp_path: Path) -> None:
    source = tmp_path / "layer1b.db"
    target = tmp_path / "layer2a.db"
    _make_l1b(source)
    conn = sqlite3.connect(source)
    conn.execute(
        """
        INSERT INTO fiscal_period VALUES
        ('c1','2025-03-31','11013','2025','2025-01-01',3,2025,1,
         '2025-03-31',0,'resolved','carried_forward','{}')
        """
    )
    conn.commit()
    conn.close()
    pinned = _pinned_map(tmp_path)

    result = run_layer2a_paths(source, target, indicator_map_path=pinned)
    by_table = {}
    for row in _rows(target):
        by_table.setdefault(row[3], set()).add(row[1])

    assert result.inserted == 5
    assert by_table["ROE_return_on_ending_equity"] == {"2025-12-31"}
    assert by_table["OPM_operating_profit_margin"] == {"2025-12-31", "2025-03-31"}

