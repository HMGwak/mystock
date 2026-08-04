"""Failing-first safety contracts for the remediated L1b opener."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from mystock.l1b import attached_layer1a
from mystock.manage.connection import open_layer1b

EXPECTED_TABLES = {
    "corp",
    "filing",
    "financial_provenance",
    "financial_quarantine",
    "fiscal_period",
    "fs_bs",
    "fs_cf",
    "fs_is",
    "identity_quarantine",
    "market_cap_daily",
    "meta",
    "price_daily",
    "dividend",
    "index_daily",
    "stock_beta",
    "rate_daily",
}


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    }


def test_characterization_fresh_l1b_enables_foreign_keys(tmp_path: Path) -> None:
    conn = open_layer1b(tmp_path / "fresh.db")
    try:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        conn.close()


def test_fresh_l1b_creates_exact_prefix_free_schema(tmp_path: Path) -> None:
    conn = open_layer1b(tmp_path / "fresh.db")
    try:
        assert _tables(conn) == EXPECTED_TABLES
    finally:
        conn.close()


def test_fresh_l1b_uses_report_grain_statement_keys(tmp_path: Path) -> None:
    conn = open_layer1b(tmp_path / "fresh.db")
    try:
        primary_key = [
            row["name"]
            for row in conn.execute("PRAGMA table_info(fs_bs)")
            if row["pk"]
        ]
        foreign_keys = {
            (row["from"], row["table"], row["to"])
            for row in conn.execute("PRAGMA foreign_key_list(fs_bs)")
        }
        assert primary_key == ["corp_code", "period_end", "reprt_code"]
        assert foreign_keys == {
            ("corp_code", "fiscal_period", "corp_code"),
            ("period_end", "fiscal_period", "period_end"),
            ("reprt_code", "fiscal_period", "reprt_code"),
        }
    finally:
        conn.close()


def test_filing_history_is_independent_of_current_corp_roster(tmp_path: Path) -> None:
    conn = open_layer1b(tmp_path / "fresh.db")
    try:
        assert list(conn.execute("PRAGMA foreign_key_list(filing)")) == []
    finally:
        conn.close()


def test_incompatible_l1b_is_rejected_without_mutation(tmp_path: Path) -> None:
    path = tmp_path / "incompatible.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE sentinel (value TEXT NOT NULL) STRICT")
        conn.execute("INSERT INTO sentinel VALUES ('preserve')")

    before_bytes = path.read_bytes()
    before_names = {item.name for item in tmp_path.iterdir()}

    try:
        opened = open_layer1b(path)
    except RuntimeError:
        pass
    else:
        opened.close()
        pytest.fail("incompatible L1b schema was accepted")

    assert path.read_bytes() == before_bytes
    assert {item.name for item in tmp_path.iterdir()} == before_names
    assert not path.with_name(f"{path.name}-wal").exists()
    assert not path.with_name(f"{path.name}-shm").exists()


def test_attached_l1a_rejects_writes_at_sqlite_boundary(tmp_path: Path) -> None:
    l1a_path = tmp_path / "layer1a.db"
    with sqlite3.connect(l1a_path) as conn:
        conn.execute("CREATE TABLE sentinel (value TEXT NOT NULL) STRICT")
        conn.execute("INSERT INTO sentinel VALUES ('preserve')")

    l1b = open_layer1b(tmp_path / "layer1b.db")
    try:
        with attached_layer1a(l1b, l1a_path):
            try:
                l1b.execute("INSERT INTO l1a.sentinel VALUES ('forbidden')")
            except sqlite3.OperationalError:
                pass
            else:
                l1b.rollback()
                pytest.fail("attached L1a accepted a write")
    finally:
        l1b.close()

    with sqlite3.connect(f"file:{l1a_path}?mode=ro", uri=True) as check:
        values = [row[0] for row in check.execute("SELECT value FROM sentinel")]
    assert values == ["preserve"]
