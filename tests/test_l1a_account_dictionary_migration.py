"""Account-dictionary migration: old-schema source -> new-schema target."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from mystock.l1a.dart.migration import migrate_account_dictionary
from mystock.manage.connection import open_layer1a

OLD_ROW_DDL = """
CREATE TABLE dart_financial_row (
    fetch_id           INTEGER NOT NULL REFERENCES fetch (id),
    response_pos       INTEGER NOT NULL,
    fs_div              TEXT NOT NULL,
    rcept_no            TEXT,
    reprt_code          TEXT,
    bsns_year           TEXT,
    corp_code           TEXT,
    sj_div               TEXT,
    sj_nm                TEXT,
    account_id           TEXT,
    account_nm           TEXT,
    account_detail       TEXT,
    thstrm_nm            TEXT,
    thstrm_amount        TEXT,
    thstrm_add_amount    TEXT,
    frmtrm_nm            TEXT,
    frmtrm_amount        TEXT,
    frmtrm_add_amount    TEXT,
    frmtrm_q_nm          TEXT,
    frmtrm_q_amount      TEXT,
    bfefrmtrm_nm         TEXT,
    bfefrmtrm_amount     TEXT,
    ord                  TEXT,
    currency             TEXT,
    PRIMARY KEY (fetch_id, response_pos)
) STRICT
"""

FETCH_DDL = """
CREATE TABLE fetch (
    id INTEGER PRIMARY KEY, source TEXT NOT NULL, endpoint TEXT NOT NULL,
    params_json TEXT NOT NULL, fetched_at TEXT NOT NULL, http_status INTEGER,
    api_status TEXT, api_message TEXT, row_count INTEGER NOT NULL DEFAULT 0,
    raw_file TEXT
) STRICT
"""

OTHER_TABLES = (
    "dart_corp", "dart_company", "dart_filing", "dart_dividend",
    "krx_daily_quote", "krx_index_daily", "krx_bond_daily",
)


def _old_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(FETCH_DDL)
    conn.execute(OLD_ROW_DDL)
    conn.execute(
        "INSERT INTO fetch VALUES (1,'dart','fnlttSinglAcntAll.json','{}',"
        "'2026-01-01T00:00:00Z',NULL,'000','ok',2,NULL)"
    )
    rows = [
        (1, 0, "CFS", "r1", "11011", "2025", "c1", "BS", "재무상태표",
         "ifrs-full_Assets", "자산총계", "-", "제25기", "100", None,
         "제24기", "90", None, None, None, None, None, "1", "KRW"),
        (1, 1, "CFS", "r1", "11011", "2025", "c1", "BS", "재무상태표",
         "ifrs-full_Assets", "자산총계", "-", "제25기", "200", None,
         "제24기", "180", None, None, None, None, None, "2", "KRW"),
        (1, 2, "CFS", "r1", "11011", "2025", "c1", "BS", "재무상태표",
         "ifrs-full_Liabilities", "부채총계", None, "제25기", "50", None,
         "제24기", "40", None, None, None, None, None, "3", "KRW"),
    ]
    placeholders = ", ".join("?" * 24)
    conn.executemany(
        f"INSERT INTO dart_financial_row VALUES ({placeholders})", rows
    )
    conn.commit()
    conn.close()


def test_migration_preserves_all_rows_and_joins_back(tmp_path: Path) -> None:
    source = tmp_path / "old.db"
    _old_db(source)
    counts = migrate_account_dictionary(source, tmp_path / "new.db")

    assert counts["dart_financial_row"] == 3
    assert counts["dart_account"] == 2

    target = sqlite3.connect(tmp_path / "new.db")
    rows = target.execute(
        "SELECT r.thstrm_amount, a.account_id, a.account_nm, a.account_detail"
        " FROM dart_financial_row r"
        " JOIN dart_account a ON a.account_pk = r.account_pk"
        " ORDER BY r.response_pos"
    ).fetchall()
    target.close()

    assert rows == [
        ("100", "ifrs-full_Assets", "자산총계", "-"),
        ("200", "ifrs-full_Assets", "자산총계", "-"),
        ("50", "ifrs-full_Liabilities", "부채총계", ""),
    ]


def test_migration_rejects_already_migrated_source(tmp_path: Path) -> None:
    fresh = open_layer1a(tmp_path / "fresh.db")
    fresh.close()
    with pytest.raises(ValueError, match="account_pk"):
        migrate_account_dictionary(tmp_path / "fresh.db", tmp_path / "out.db")


def test_new_rows_share_one_dictionary_entry(tmp_path: Path) -> None:
    from mystock.l1a.dart.load import load_financials

    conn = open_layer1a(tmp_path / "live.db")
    row = {
        "rcept_no": "r1", "reprt_code": "11011", "bsns_year": "2025",
        "corp_code": "c1", "sj_div": "BS", "account_id": "ifrs-full_Assets",
        "account_nm": "자산총계", "account_detail": "-",
        "thstrm_amount": "100", "ord": "1", "currency": "KRW",
    }
    load_financials(conn, corp_code="c1", bsns_year="2025", reprt_code="11011",
                    fs_div="CFS", rows=[row, dict(row)], api_status="000",
                    api_message="ok")
    pks = conn.execute(
        "SELECT DISTINCT account_pk FROM dart_financial_row"
    ).fetchall()
    assert len(pks) == 1
    conn.close()
