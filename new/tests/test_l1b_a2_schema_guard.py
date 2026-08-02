"""A2 must fail before mutating an L1b database with the old table shape."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from mystock.db.derive.accounts import derive_accounts
from mystock.db.storage.connection import (
    SCHEMA_DIR,
    assert_layer1b_a2_schema,
    open_layer1b,
)


def _create_pre_a2_l1b(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            CREATE TABLE fs_bs (
                corp_code TEXT NOT NULL,
                bsns_year TEXT NOT NULL,
                reprt_code TEXT NOT NULL,
                fs_div TEXT NOT NULL,
                period_end TEXT NOT NULL,
                period_start TEXT,
                period_months INTEGER,
                currency TEXT,
                total_assets INTEGER,
                source_rcept_no TEXT,
                available_at TEXT,
                has_later_correction INTEGER NOT NULL,
                mapping_conflicts_json TEXT,
                PRIMARY KEY (corp_code, bsns_year, reprt_code)
            ) STRICT;
            INSERT INTO fs_bs (
                corp_code, bsns_year, reprt_code, fs_div, period_end,
                has_later_correction
            ) VALUES ('legacy', '2025', '11011', 'OFS', '2025-12-31', 0);
            """
        )
        conn.commit()
    finally:
        conn.close()


def test_pre_a2_l1b_schema_fails_before_accounts_delete(tmp_path: Path) -> None:
    l1b_path = tmp_path / "legacy-l1b.db"
    _create_pre_a2_l1b(l1b_path)
    l1b = sqlite3.connect(l1b_path)
    l1b.row_factory = sqlite3.Row
    try:
        before = l1b.execute("SELECT COUNT(*) FROM fs_bs").fetchone()[0]
        with pytest.raises(RuntimeError, match="incompatible with A2; no rows were changed"):
            derive_accounts(l1b, tmp_path / "unused-l1a.db")
        after = l1b.execute("SELECT COUNT(*) FROM fs_bs").fetchone()[0]
        assert (before, after) == (1, 1)
    finally:
        l1b.close()


def test_new_a2_l1b_schema_has_enforced_rebuildable_foreign_keys(tmp_path: Path) -> None:
    l1b = open_layer1b(tmp_path / "fresh-l1b.db")
    try:
        is_columns = {row["name"] for row in l1b.execute("PRAGMA table_info(fs_is)")}
        assert "eps_basic" not in is_columns
        assert "eps_diluted" not in is_columns
        market_cap_keys = {
            (row["from"], row["table"], row["to"])
            for row in l1b.execute("PRAGMA foreign_key_list(market_cap_daily)")
        }
        assert market_cap_keys == {("stock_code", "corp", "stock_code")}
        for table in ("fs_bs", "fs_is", "fs_cf", "financial_provenance"):
            foreign_keys = {
                (row["from"], row["table"], row["to"])
                for row in l1b.execute(f"PRAGMA foreign_key_list({table})")
            }
            assert {
                ("corp_code", "fiscal_period", "corp_code"),
                ("period_end", "fiscal_period", "period_end"),
                ("reprt_code", "fiscal_period", "reprt_code"),
            } <= foreign_keys
        with pytest.raises(sqlite3.IntegrityError):
            l1b.execute(
                "INSERT INTO market_cap_daily "
                "VALUES ('000001', '2026-01-01', 1, 0, 1, 0, '[]')"
            )
    finally:
        l1b.close()


def test_a2_guard_rejects_missing_shipped_check_constraint() -> None:
    sql = (SCHEMA_DIR / "layer1b.sql").read_text(encoding="utf-8")
    check = "        CHECK (reprt_code IN ('11013','11012','11014','11011')),\n"
    assert check in sql
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(sql.replace(check, ",\n", 1))
    try:
        with pytest.raises(RuntimeError, match="incompatible with A2"):
            assert_layer1b_a2_schema(conn)
    finally:
        conn.close()


def test_a2_guard_rejects_missing_shipped_index() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript((SCHEMA_DIR / "layer1b.sql").read_text(encoding="utf-8"))
    conn.execute("DROP INDEX ix_filing_combo")
    try:
        with pytest.raises(RuntimeError, match="incompatible with A2"):
            assert_layer1b_a2_schema(conn)
    finally:
        conn.close()
