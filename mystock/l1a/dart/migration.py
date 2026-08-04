"""One-time migration: dart_financial_row account strings -> dart_account pk."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from mystock.manage.connection import open_layer1a, sqlite_uri

PASSTHROUGH_TABLES = (
    "fetch",
    "dart_corp",
    "dart_company",
    "dart_filing",
    "dart_dividend",
    "krx_daily_quote",
    "krx_index_daily",
    "krx_bond_daily",
)


def migrate_account_dictionary(
    source_path: Path | str, target_path: Path | str
) -> dict[str, int]:
    """Build a new-schema L1a at target_path from an old-schema source."""
    source = sqlite3.connect(sqlite_uri(Path(source_path), mode="ro"), uri=True)
    try:
        columns = {
            row[1]
            for row in source.execute("PRAGMA table_info(dart_financial_row)")
        }
        if "account_pk" in columns:
            raise ValueError("source already uses account_pk")
        if "account_id" not in columns:
            raise ValueError("source has no account_id column")

        target = open_layer1a(target_path)
        try:
            target.execute("ATTACH DATABASE ? AS old", (str(Path(source_path)),))
            target.execute("BEGIN IMMEDIATE")
            existing = {
                row[0]
                for row in target.execute(
                    "SELECT name FROM old.sqlite_master WHERE type='table'"
                )
            }
            for table in PASSTHROUGH_TABLES:
                if table in existing:
                    target.execute(f"INSERT INTO {table} SELECT * FROM old.{table}")

            target.execute(
                """
                INSERT INTO dart_account (account_id, account_nm, account_detail)
                SELECT DISTINCT
                    COALESCE(account_id, ''),
                    COALESCE(account_nm, ''),
                    COALESCE(account_detail, '')
                FROM old.dart_financial_row
                """
            )
            target.execute(
                """
                INSERT INTO dart_financial_row
                SELECT
                    r.fetch_id, r.response_pos, r.fs_div, r.rcept_no, r.reprt_code,
                    r.bsns_year, r.corp_code, r.sj_div, r.sj_nm, a.account_pk,
                    r.thstrm_nm, r.thstrm_amount, r.thstrm_add_amount,
                    r.frmtrm_nm, r.frmtrm_amount, r.frmtrm_add_amount,
                    r.frmtrm_q_nm, r.frmtrm_q_amount,
                    r.bfefrmtrm_nm, r.bfefrmtrm_amount, r.ord, r.currency
                FROM old.dart_financial_row r
                JOIN dart_account a
                  ON a.account_id = COALESCE(r.account_id, '')
                 AND a.account_nm = COALESCE(r.account_nm, '')
                 AND a.account_detail = COALESCE(r.account_detail, '')
                """
            )
            target.commit()
            target.execute("DETACH DATABASE old")
        except BaseException:
            target.rollback()
            raise
        finally:
            target.close()
    finally:
        source.close()

    check = sqlite3.connect(sqlite_uri(Path(target_path), mode="ro"), uri=True)
    try:
        counts = {
            table: check.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in (*PASSTHROUGH_TABLES, "dart_financial_row", "dart_account")
        }
    finally:
        check.close()
    return counts
