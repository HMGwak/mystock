"""Storage foundation tests: connection pragmas, migration runner, immutability triggers."""

import shutil
import sqlite3
from pathlib import Path

import pytest

from mystock.db.storage import database, schema
from mystock.db.storage.database import backup, connect
from mystock.db.storage.schema import SchemaError, apply_schema

EXPECTED_TABLES = {
    "meta_schema_migration",
    "meta_api_quota_day",
    "l1a_ingestion_run",
    "l1a_raw_file",
    "l1a_normalization_run",
    "l1b_corporation",
    "l1b_corporation_profile",
    "l1b_security",
    "l1b_filing",
    "l1b_report_period",
    "l1b_account_value",
    "l1b_market_observation",
    "l1b_price_daily",
    "l2_compute_run",
    "l2_indicator_value",
    "l2_screen_run",
    "l2_screen_result",
}


def table_names(conn: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        if not row[0].startswith("sqlite_")
    }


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


def test_fresh_db_migrates_fully(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db" / "mystock.db")
    applied = apply_schema(conn)

    assert [f.path.name for f in applied] == [
        "0001_initial.sql",
        "0002_layer_prefixes.sql",
        "0003_price_daily.sql",
        "0004_krx_source.sql",
        "0005_quota_unlimited.sql",
    ]
    assert table_names(conn) == EXPECTED_TABLES
    assert len(EXPECTED_TABLES) == 17

    # meta_schema_migration recorded each file's sha256
    rows = conn.execute(
        "SELECT version, name, sha256 FROM meta_schema_migration"
    ).fetchall()
    assert len(rows) == 5
    assert rows[0][0] == "0001"
    assert rows[0][1] == "initial"
    assert rows[0][2] == schema.discover()[0].sha256
    assert rows[1][0] == "0002"
    assert rows[1][1] == "layer_prefixes"
    assert rows[1][2] == schema.discover()[1].sha256
    assert rows[2][0] == "0003"
    assert rows[2][1] == "price_daily"
    assert rows[2][2] == schema.discover()[2].sha256
    assert rows[3][0] == "0004"
    assert rows[3][1] == "krx_source"
    assert rows[3][2] == schema.discover()[3].sha256
    assert rows[4][0] == "0005"
    assert rows[4][1] == "quota_unlimited"
    assert rows[4][2] == schema.discover()[4].sha256

    # pragmas as required
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    conn.close()


def test_rerun_is_noop(tmp_path: Path) -> None:
    db_path = tmp_path / "db" / "mystock.db"
    conn = connect(db_path)
    apply_schema(conn)

    second = apply_schema(conn)
    assert second == []
    # still exactly four recorded migrations, and no backup copies were made
    assert conn.execute("SELECT COUNT(*) FROM meta_schema_migration").fetchone()[0] == 5
    assert list(db_path.parent.glob("*.backup-*")) == []
    assert table_names(conn) == EXPECTED_TABLES
    conn.close()


def test_tampered_migration_refused(tmp_path: Path) -> None:
    # Work on a copy of the migrations dir so the real file is never touched.
    dir_copy = tmp_path / "schema_versions"
    shutil.copytree(schema.SCHEMA_DIR, dir_copy)

    conn = connect(tmp_path / "db" / "mystock.db")
    apply_schema(conn, schema_dir=dir_copy)

    target = dir_copy / "0001_initial.sql"
    target.write_text(target.read_text(encoding="utf-8") + "\n-- tampered\n", encoding="utf-8")

    with pytest.raises(SchemaError, match="checksum changed"):
        apply_schema(conn, schema_dir=dir_copy)
    conn.close()


def test_pending_migration_applies_and_backs_up(tmp_path: Path) -> None:
    dir_copy = tmp_path / "schema_versions"
    shutil.copytree(schema.SCHEMA_DIR, dir_copy)

    db_path = tmp_path / "db" / "mystock.db"
    conn = connect(db_path)
    apply_schema(conn, schema_dir=dir_copy)

    (dir_copy / "0006_second.sql").write_text(
        "CREATE TABLE second_probe (id INTEGER PRIMARY KEY) STRICT;\n", encoding="utf-8"
    )
    applied = apply_schema(conn, schema_dir=dir_copy)

    assert [f.path.name for f in applied] == ["0006_second.sql"]
    assert "second_probe" in table_names(conn)
    assert conn.execute("SELECT COUNT(*) FROM meta_schema_migration").fetchone()[0] == 6
    # an existing non-empty DB was backed up before applying the pending file
    backups = list(db_path.parent.glob("*.backup-*"))
    assert len(backups) == 1
    conn.close()


def test_bookkeeping_table_renamed_by_0002(tmp_path: Path) -> None:
    """A DB that applied 0001 (schema_migration) records 0002 in meta_schema_migration."""
    dir_copy = tmp_path / "schema_versions"
    shutil.copytree(schema.SCHEMA_DIR, dir_copy)
    layer_prefixes = (dir_copy / "0002_layer_prefixes.sql").read_bytes()
    (dir_copy / "0002_layer_prefixes.sql").unlink()
    # 0003 references l1b_security, which only exists after the 0002 renames;
    # stage it out for the pre-0002 phase and restore it afterwards. 0004
    # depends on the 0002 renames too, so it is staged out as well.
    price_daily = (dir_copy / "0003_price_daily.sql").read_bytes()
    (dir_copy / "0003_price_daily.sql").unlink()
    krx_source = (dir_copy / "0004_krx_source.sql").read_bytes()
    (dir_copy / "0004_krx_source.sql").unlink()
    quota_unlimited = (dir_copy / "0005_quota_unlimited.sql").read_bytes()
    (dir_copy / "0005_quota_unlimited.sql").unlink()

    conn = connect(tmp_path / "db" / "mystock.db")
    apply_schema(conn, schema_dir=dir_copy)
    # pre-0002 state: bookkeeping lives under the old name, tables unprefixed
    assert conn.execute("SELECT COUNT(*) FROM schema_migration").fetchone()[0] == 1
    assert "raw_file" in table_names(conn)

    (dir_copy / "0002_layer_prefixes.sql").write_bytes(layer_prefixes)
    (dir_copy / "0003_price_daily.sql").write_bytes(price_daily)
    (dir_copy / "0004_krx_source.sql").write_bytes(krx_source)
    (dir_copy / "0005_quota_unlimited.sql").write_bytes(quota_unlimited)
    applied = apply_schema(conn, schema_dir=dir_copy)

    assert [f.path.name for f in applied] == [
        "0002_layer_prefixes.sql",
        "0003_price_daily.sql",
        "0004_krx_source.sql",
        "0005_quota_unlimited.sql",
    ]
    assert table_names(conn) == EXPECTED_TABLES
    # all rows now live under the new bookkeeping name; old name is gone
    versions = [
        row[0] for row in conn.execute("SELECT version FROM meta_schema_migration ORDER BY version")
    ]
    assert versions == ["0001", "0002", "0003", "0004", "0005"]
    assert "schema_migration" not in table_names(conn)
    conn.close()


def test_0003_applies_on_0002_db_and_is_immutable(tmp_path: Path) -> None:
    """A DB at 0002 applies 0003 cleanly; tampering with 0003 is refused."""
    dir_copy = tmp_path / "schema_versions"
    shutil.copytree(schema.SCHEMA_DIR, dir_copy)
    price_daily = (dir_copy / "0003_price_daily.sql").read_bytes()
    (dir_copy / "0003_price_daily.sql").unlink()

    db_path = tmp_path / "db" / "mystock.db"
    conn = connect(db_path)
    apply_schema(conn, schema_dir=dir_copy)
    assert "l1b_price_daily" not in table_names(conn)

    (dir_copy / "0003_price_daily.sql").write_bytes(price_daily)
    applied = apply_schema(conn, schema_dir=dir_copy)
    assert [f.path.name for f in applied] == ["0003_price_daily.sql"]
    assert "l1b_price_daily" in table_names(conn)
    # PK + trade_date index exist
    indexes = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='l1b_price_daily'"
        )
    }
    assert "ix_l1b_price_daily_trade_date" in indexes
    # an existing non-empty DB was backed up before applying
    assert len(list(db_path.parent.glob("*.backup-*"))) == 1

    # rerun is a no-op; tampering with the applied file is refused
    assert apply_schema(conn, schema_dir=dir_copy) == []
    target = dir_copy / "0003_price_daily.sql"
    target.write_text(target.read_text(encoding="utf-8") + "\n-- tampered\n", encoding="utf-8")
    with pytest.raises(SchemaError, match="checksum changed"):
        apply_schema(conn, schema_dir=dir_copy)
    conn.close()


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
