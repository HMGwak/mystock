"""Storage foundation tests: connection pragmas, migration runner, immutability triggers."""

import shutil
import sqlite3
from pathlib import Path

import pytest

from mystock.storage import database, migrations
from mystock.storage.database import backup, connect
from mystock.storage.migrations import MigrationError, migrate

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
    applied = migrate(conn)

    assert [f.path.name for f in applied] == ["0001_initial.sql", "0002_layer_prefixes.sql"]
    assert table_names(conn) == EXPECTED_TABLES
    assert len(EXPECTED_TABLES) == 16

    # meta_schema_migration recorded each file's sha256
    rows = conn.execute("SELECT version, name, sha256 FROM meta_schema_migration").fetchall()
    assert len(rows) == 2
    assert rows[0][0] == "0001"
    assert rows[0][1] == "initial"
    assert rows[0][2] == migrations.discover()[0].sha256
    assert rows[1][0] == "0002"
    assert rows[1][1] == "layer_prefixes"
    assert rows[1][2] == migrations.discover()[1].sha256

    # pragmas as required
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    conn.close()


def test_rerun_is_noop(tmp_path: Path) -> None:
    db_path = tmp_path / "db" / "mystock.db"
    conn = connect(db_path)
    migrate(conn)

    second = migrate(conn)
    assert second == []
    # still exactly two recorded migrations, and no backup copies were made
    assert conn.execute("SELECT COUNT(*) FROM meta_schema_migration").fetchone()[0] == 2
    assert list(db_path.parent.glob("*.backup-*")) == []
    assert table_names(conn) == EXPECTED_TABLES
    conn.close()


def test_tampered_migration_refused(tmp_path: Path) -> None:
    # Work on a copy of the migrations dir so the real file is never touched.
    dir_copy = tmp_path / "migrations"
    shutil.copytree(migrations.MIGRATIONS_DIR, dir_copy)

    conn = connect(tmp_path / "db" / "mystock.db")
    migrate(conn, migrations_dir=dir_copy)

    target = dir_copy / "0001_initial.sql"
    target.write_text(target.read_text(encoding="utf-8") + "\n-- tampered\n", encoding="utf-8")

    with pytest.raises(MigrationError, match="checksum changed"):
        migrate(conn, migrations_dir=dir_copy)
    conn.close()


def test_pending_migration_applies_and_backs_up(tmp_path: Path) -> None:
    dir_copy = tmp_path / "migrations"
    shutil.copytree(migrations.MIGRATIONS_DIR, dir_copy)

    db_path = tmp_path / "db" / "mystock.db"
    conn = connect(db_path)
    migrate(conn, migrations_dir=dir_copy)

    (dir_copy / "0003_second.sql").write_text(
        "CREATE TABLE second_probe (id INTEGER PRIMARY KEY) STRICT;\n", encoding="utf-8"
    )
    applied = migrate(conn, migrations_dir=dir_copy)

    assert [f.path.name for f in applied] == ["0003_second.sql"]
    assert "second_probe" in table_names(conn)
    assert conn.execute("SELECT COUNT(*) FROM meta_schema_migration").fetchone()[0] == 3
    # an existing non-empty DB was backed up before applying the pending file
    backups = list(db_path.parent.glob("*.backup-*"))
    assert len(backups) == 1
    conn.close()


def test_bookkeeping_table_renamed_by_0002(tmp_path: Path) -> None:
    """A DB that applied 0001 (schema_migration) records 0002 in meta_schema_migration."""
    dir_copy = tmp_path / "migrations"
    shutil.copytree(migrations.MIGRATIONS_DIR, dir_copy)
    layer_prefixes = (dir_copy / "0002_layer_prefixes.sql").read_bytes()
    (dir_copy / "0002_layer_prefixes.sql").unlink()

    conn = connect(tmp_path / "db" / "mystock.db")
    migrate(conn, migrations_dir=dir_copy)
    # pre-0002 state: bookkeeping lives under the old name, tables unprefixed
    assert conn.execute("SELECT COUNT(*) FROM schema_migration").fetchone()[0] == 1
    assert "raw_file" in table_names(conn)

    (dir_copy / "0002_layer_prefixes.sql").write_bytes(layer_prefixes)
    applied = migrate(conn, migrations_dir=dir_copy)

    assert [f.path.name for f in applied] == ["0002_layer_prefixes.sql"]
    assert table_names(conn) == EXPECTED_TABLES
    # both rows now live under the new bookkeeping name; old name is gone
    versions = [
        row[0] for row in conn.execute("SELECT version FROM meta_schema_migration ORDER BY version")
    ]
    assert versions == ["0001", "0002"]
    assert "schema_migration" not in table_names(conn)
    conn.close()


def test_raw_file_update_and_delete_blocked(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db" / "mystock.db")
    migrate(conn)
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
    migrate(conn)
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
    migrate(conn)  # in-memory: migrates without touching the filesystem
    assert table_names(conn) == EXPECTED_TABLES
    conn.close()
