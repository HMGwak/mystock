"""Schema-version runner tests: discovery, checksums, incremental apply."""

import shutil
from pathlib import Path

import pytest

from mystock.db.storage import schema
from mystock.db.storage.database import connect
from mystock.db.storage.schema import SchemaError, apply_schema
from tests.unit.conftest import EXPECTED_TABLES, table_names


def test_fresh_db_migrates_fully(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db" / "mystock.db")
    applied = apply_schema(conn)

    assert [f.path.name for f in applied] == [
        "0001_initial.sql",
        "0002_layer_prefixes.sql",
        "0003_price_daily.sql",
        "0004_krx_source.sql",
        "0005_quota_unlimited.sql",
        "0006_drop_market_observation.sql",
        "0007_price_daily_krx_default.sql",
    ]
    assert table_names(conn) == EXPECTED_TABLES
    assert len(EXPECTED_TABLES) == 16

    # meta_schema_migration recorded each file's sha256
    rows = conn.execute(
        "SELECT version, name, sha256 FROM meta_schema_migration"
    ).fetchall()
    assert len(rows) == 7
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
    assert rows[5][0] == "0006"
    assert rows[5][1] == "drop_market_observation"
    assert rows[5][2] == schema.discover()[5].sha256
    assert rows[6][0] == "0007"
    assert rows[6][1] == "price_daily_krx_default"
    assert rows[6][2] == schema.discover()[6].sha256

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
    assert conn.execute("SELECT COUNT(*) FROM meta_schema_migration").fetchone()[0] == 7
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

    (dir_copy / "0008_second.sql").write_text(
        "CREATE TABLE second_probe (id INTEGER PRIMARY KEY) STRICT;\n", encoding="utf-8"
    )
    applied = apply_schema(conn, schema_dir=dir_copy)

    assert [f.path.name for f in applied] == ["0008_second.sql"]
    assert "second_probe" in table_names(conn)
    assert conn.execute("SELECT COUNT(*) FROM meta_schema_migration").fetchone()[0] == 8
    # an existing non-empty DB was backed up before applying the pending file
    backups = list(db_path.parent.glob("*.backup-*"))
    assert len(backups) == 1
    conn.close()


def test_pre_0002_db_migrates_bookkeeping_table_rename(tmp_path: Path) -> None:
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
    drop_market_obs = (dir_copy / "0006_drop_market_observation.sql").read_bytes()
    (dir_copy / "0006_drop_market_observation.sql").unlink()
    price_daily_krx_default = (dir_copy / "0007_price_daily_krx_default.sql").read_bytes()
    (dir_copy / "0007_price_daily_krx_default.sql").unlink()

    conn = connect(tmp_path / "db" / "mystock.db")
    apply_schema(conn, schema_dir=dir_copy)
    # pre-0002 state: bookkeeping lives under the old name, tables unprefixed
    assert conn.execute("SELECT COUNT(*) FROM schema_migration").fetchone()[0] == 1
    assert "raw_file" in table_names(conn)

    (dir_copy / "0002_layer_prefixes.sql").write_bytes(layer_prefixes)
    (dir_copy / "0003_price_daily.sql").write_bytes(price_daily)
    (dir_copy / "0004_krx_source.sql").write_bytes(krx_source)
    (dir_copy / "0005_quota_unlimited.sql").write_bytes(quota_unlimited)
    (dir_copy / "0006_drop_market_observation.sql").write_bytes(drop_market_obs)
    (dir_copy / "0007_price_daily_krx_default.sql").write_bytes(price_daily_krx_default)
    applied = apply_schema(conn, schema_dir=dir_copy)

    assert [f.path.name for f in applied] == [
        "0002_layer_prefixes.sql",
        "0003_price_daily.sql",
        "0004_krx_source.sql",
        "0005_quota_unlimited.sql",
        "0006_drop_market_observation.sql",
        "0007_price_daily_krx_default.sql",
    ]
    assert table_names(conn) == EXPECTED_TABLES
    # all rows now live under the new bookkeeping name; old name is gone
    versions = [
        row[0] for row in conn.execute("SELECT version FROM meta_schema_migration ORDER BY version")
    ]
    assert versions == ["0001", "0002", "0003", "0004", "0005", "0006", "0007"]
    assert "schema_migration" not in table_names(conn)
    conn.close()


def test_price_daily_migration_applies_incrementally_and_stays_immutable(tmp_path: Path) -> None:
    """A DB at 0002 applies 0003 cleanly; tampering with 0003 is refused."""
    dir_copy = tmp_path / "schema_versions"
    shutil.copytree(schema.SCHEMA_DIR, dir_copy)
    price_daily = (dir_copy / "0003_price_daily.sql").read_bytes()
    (dir_copy / "0003_price_daily.sql").unlink()
    # 0007 rebuilds l1b_price_daily; it cannot run before 0003 creates it.
    price_daily_krx_default = (dir_copy / "0007_price_daily_krx_default.sql").read_bytes()
    (dir_copy / "0007_price_daily_krx_default.sql").unlink()

    db_path = tmp_path / "db" / "mystock.db"
    conn = connect(db_path)
    apply_schema(conn, schema_dir=dir_copy)
    assert "l1b_price_daily" not in table_names(conn)

    (dir_copy / "0003_price_daily.sql").write_bytes(price_daily)
    (dir_copy / "0007_price_daily_krx_default.sql").write_bytes(price_daily_krx_default)
    applied = apply_schema(conn, schema_dir=dir_copy)
    assert [f.path.name for f in applied] == [
        "0003_price_daily.sql",
        "0007_price_daily_krx_default.sql",
    ]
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
