"""Lossless merge coverage for a diverged DART collection database."""

import gzip
import hashlib
import sqlite3
from pathlib import Path

from mystock.storage.database import connect
from mystock.storage.merge_dart import merge_dart_database
from mystock.storage.migrations import migrate


def _seed_corporation(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO l1b_corporation (id, corp_code, corp_name, created_at)"
        " VALUES (1, '00126380', '삼성전자', '2026-07-31T00:00:00.000Z')"
    )
    conn.commit()


def _seed_krx_collision(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO l1a_ingestion_run (id, source, kind, started_at, outcome)"
        " VALUES (2, 'krx', 'bydd', '2026-07-31T01:00:00.000Z', 'complete')"
    )
    conn.execute(
        "INSERT INTO l1a_raw_file ("
        " id, ingestion_run_id, source, endpoint, request_fingerprint, request_json,"
        " requested_at, received_at, http_status, storage_codec, file_path, payload_sha256"
        " ) VALUES (2, 2, 'krx', 'krx.sto/stk_bydd_trd', 'krx:20260731', '{}',"
        " '2026-07-31T01:00:00.000Z', '2026-07-31T01:00:01.000Z', 200, 'gzip',"
        " 'l1_raw/market/krx.json.gz', 'krx-digest')"
    )
    conn.commit()


def _seed_dart_collision(conn: sqlite3.Connection, data_root: Path) -> bytes:
    payload = b'{"status":"000","list":[]}'
    relative_path = Path("l1_raw/dart/financials/00126380/2026/11011_CFS.json.gz")
    raw_path = data_root / relative_path
    raw_path.parent.mkdir(parents=True)
    raw_path.write_bytes(gzip.compress(payload, mtime=0))
    conn.execute(
        "INSERT INTO l1a_ingestion_run (id, source, kind, started_at, outcome)"
        " VALUES (2, 'dart', 'financials', '2026-07-31T02:00:00.000Z', 'complete')"
    )
    conn.execute(
        "INSERT INTO l1a_raw_file ("
        " id, ingestion_run_id, source, endpoint, request_fingerprint, revision_token,"
        " request_json, requested_at, received_at, http_status, vendor_status,"
        " storage_codec, file_path, payload_sha256"
        " ) VALUES (2, 2, 'dart', 'fnlttSinglAcntAll.json', 'dart-fp', 'receipt-1', '{}',"
        " '2026-07-31T02:00:00.000Z', '2026-07-31T02:00:01.000Z', 200, '000',"
        " 'gzip', ?, ?)",
        (str(relative_path), hashlib.sha256(payload).hexdigest()),
    )
    conn.execute(
        "INSERT INTO l1a_normalization_run ("
        " id, raw_file_id, normalizer_version, outcome, started_at"
        " ) VALUES (2, 2, 'financials.v1', 'data', '2026-07-31T02:00:02.000Z')"
    )
    conn.execute(
        "INSERT INTO l1b_filing ("
        " id, corporation_id, receipt_no, business_year, report_code, statement_scope,"
        " created_at"
        " ) VALUES (1, 1, '20260731000001', '2026', '11011', 'CFS',"
        " '2026-07-31T02:00:02.000Z')"
    )
    conn.execute(
        "INSERT INTO l1b_report_period ("
        " id, filing_id, statement_kind, source_column, period_role, value_semantics,"
        " period_end"
        " ) VALUES (1, 1, 'BS', 'thstrm_amount', 'current', 'instant', '2026-12-31')"
    )
    conn.execute(
        "INSERT INTO l1b_account_value ("
        " id, report_period_id, row_ordinal, statement_scope, account_name, amount_text"
        " ) VALUES (1, 1, 1, 'CFS', '자산총계', '1000')"
    )
    conn.commit()
    return payload


def test_merge_preserves_krx_and_remaps_dart_ids(tmp_path: Path) -> None:
    main_root = tmp_path / "main"
    temp_root = tmp_path / "temp"
    main = connect(main_root / "db/mystock.db")
    temp = connect(temp_root / "db/mystock.db")
    migrate(main)
    migrate(temp)
    _seed_corporation(main)
    _seed_corporation(temp)
    _seed_krx_collision(main)
    payload = _seed_dart_collision(temp, temp_root)
    main.close()
    temp.close()

    result = merge_dart_database(
        main_root / "db/mystock.db",
        temp_root / "db/mystock.db",
        main_data_root=main_root,
        temp_data_root=temp_root,
    )

    merged = connect(main_root / "db/mystock.db")
    assert result.raw_files == 1
    assert result.filings == 1
    assert merged.execute("SELECT COUNT(*) FROM l1a_raw_file WHERE source='krx'").fetchone()[0] == 1
    dart_raw = merged.execute(
        "SELECT id, ingestion_run_id, file_path FROM l1a_raw_file WHERE source='dart'"
    ).fetchone()
    assert dart_raw[0] != 2
    assert dart_raw[1] != 2
    assert gzip.decompress((main_root / dart_raw[2]).read_bytes()) == payload
    assert merged.execute("PRAGMA foreign_key_check").fetchall() == []
    assert merged.execute("SELECT amount_text FROM l1b_account_value").fetchone()[0] == "1000"
    merged.close()

    second = merge_dart_database(
        main_root / "db/mystock.db",
        temp_root / "db/mystock.db",
        main_data_root=main_root,
        temp_data_root=temp_root,
    )
    assert second.raw_files == 0
    assert second.filings == 0
