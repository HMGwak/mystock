"""Database connection helper tests: pragmas, backup, immutability triggers."""

import sqlite3
from pathlib import Path

import pytest

from mystock.db.storage import database
from mystock.db.storage.database import backup, connect
from mystock.db.storage.schema import apply_schema
from tests.unit.conftest import EXPECTED_TABLES, table_names


def insert_raw_file(conn: sqlite3.Connection) -> int:
    conn.execute(
        "INSERT INTO l1a_ingestion_run (id, source, kind, started_at)"
        " VALUES (1, 'dart', 'financials', '2026-07-30T00:00:00.000Z')"
    )
    conn.execute(
        "INSERT INTO l1a_raw_file ("
        " id, ingestion_run_id, source, endpoint, request_fingerprint,"
        " revision_token, request_json, requested_at, received_at, http_status,"
        " vendor_status, vendor_message, storage_codec, file_path, payload_sha256"
        " ) VALUES ("
        " 1, 1, 'dart', 'fnlttSinglAcntAll', 'fp-abc',"
        " '20260730000001', '{\"corp_code\":\"00126380\"}', '2026-07-30T00:00:01.000Z',"
        " '2026-07-30T00:00:02.000Z', 200, '000', 'OK', 'gzip',"
        " 'data/l1_raw/dart/financials/00126380/2025/11011_CFS.json.gz', 'deadbeef'"
        " )"
    )
    conn.commit()
    return 1


def test_price_daily_first_write_wins(tmp_path: Path) -> None:
    """INSERT OR IGNORE: the PK rejects duplicates and the first row survives."""
    conn = connect(tmp_path / "db" / "mystock.db")
    apply_schema(conn)
    conn.execute(
        "INSERT INTO l1b_security (id, corporation_id, stock_code, security_name, created_at)"
        " VALUES (1, NULL, '005930', '삼성전자', '2026-07-31T00:00:00.000Z')"
    )
    conn.execute(
        "INSERT OR IGNORE INTO l1b_price_daily ("
        " security_id, trade_date, open_text, high_text, low_text, close_text, volume_text,"
        " amount_text, marcap_text, listed_shares_text, source, first_ingested_at"
        " ) VALUES (1, '2026-07-30', '70000', '71000', '69000', '70500', '12345678',"
        " NULL, NULL, NULL, 'fdr', '2026-07-31T00:00:00.000Z')"
    )
    cursor = conn.execute(
        "INSERT OR IGNORE INTO l1b_price_daily ("
        " security_id, trade_date, close_text, source, first_ingested_at"
        " ) VALUES (1, '2026-07-30', '99999', 'fdr', '2026-07-31T01:00:00.000Z')"
    )
    assert cursor.rowcount == 0
    row = conn.execute(
        "SELECT open_text, close_text, volume_text, amount_text, marcap_text,"
        " listed_shares_text, source, first_ingested_at FROM l1b_price_daily"
        " WHERE security_id = 1 AND trade_date = '2026-07-30'"
    ).fetchone()
    assert row == (
        "70000",
        "70500",
        "12345678",
        None,
        None,
        None,
        "fdr",
        "2026-07-31T00:00:00.000Z",
    )
    conn.close()


def test_raw_file_update_and_delete_blocked(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db" / "mystock.db")
    apply_schema(conn)
    raw_id = insert_raw_file(conn)

    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("UPDATE l1a_raw_file SET http_status = 500 WHERE id = ?", (raw_id,))
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("DELETE FROM l1a_raw_file WHERE id = ?", (raw_id,))
    # row untouched
    assert conn.execute("SELECT http_status FROM l1a_raw_file WHERE id = 1").fetchone()[0] == 200
    conn.close()


def test_backup_helper_roundtrip(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db" / "mystock.db")
    apply_schema(conn)
    dest = backup(conn, tmp_path / "copy" / "backup.db")
    assert dest.exists() and dest.stat().st_size > 0

    clone = connect(dest)
    assert table_names(clone) == EXPECTED_TABLES
    clone.close()
    conn.close()


def test_connect_rejects_bad_path(tmp_path: Path) -> None:
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("plain file", encoding="utf-8")
    with pytest.raises(OSError):
        connect(blocker / "mystock.db")


def test_database_file_memory() -> None:
    conn = connect(":memory:")
    assert database.database_file(conn) is None
    apply_schema(conn)  # in-memory: migrates without touching the filesystem
    assert table_names(conn) == EXPECTED_TABLES
    conn.close()
