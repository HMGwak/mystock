"""Raw-file path portability: relative storage + resolution."""

from __future__ import annotations

import gzip
import hashlib
import sqlite3
from pathlib import Path

from mystock.db.ingestion.dart import FetchedPayload, RawFileStore, request_fingerprint
from mystock.db.storage.database import resolve_stored_path, stored_path_text
from mystock.db.storage.schema import apply_schema


def test_stored_path_text_relative_under_data_root(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    target = data_root / "l1_raw" / "dart" / "company" / "00126380.json.gz"
    assert stored_path_text(target, data_root) == "l1_raw/dart/company/00126380.json.gz"


def test_stored_path_text_absolute_outside_data_root(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    outside = tmp_path / "elsewhere" / "x.json.gz"
    assert stored_path_text(outside, data_root) == str(outside)


def test_resolve_stored_path_relative_and_legacy_absolute(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    assert resolve_stored_path(Path("l1_raw/a.json.gz"), data_root) == (
        data_root / "l1_raw" / "a.json.gz"
    )
    legacy = tmp_path / "abs" / "b.json.gz"
    assert resolve_stored_path(legacy, data_root) == legacy
    assert resolve_stored_path(Path("l1_raw/a.json.gz"), None) == Path("l1_raw/a.json.gz")


def _payload(body: bytes, params: dict[str, str]) -> FetchedPayload:
    return FetchedPayload(
        endpoint="test.json",
        params=params,
        body=body,
        http_status=200,
        vendor_status="000",
        vendor_message=None,
        requested_at="2026-07-31T00:00:00",
        received_at="2026-07-31T00:00:01",
    )


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    apply_schema(conn)
    conn.execute(
        "INSERT INTO l1a_ingestion_run (id, source, kind, started_at, finished_at, outcome)"
        " VALUES (1, 'dart', 'test', '2026-07-31', '2026-07-31', 'complete')"
    )
    return conn


def test_raw_file_store_relative_roundtrip(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    directory = data_root / "l1_raw" / "dart" / "company"
    conn = _db()
    store = RawFileStore(conn, data_root)
    body = b'{"status":"000","list":[]}'
    params = {"corp_code": "00126380"}
    stored = store.save(
        ingestion_run_id=1,
        source="dart",
        endpoint="test.json",
        params=params,
        payload=_payload(body, params),
        directory=directory,
        filename="00126380.json.gz",
        codec="gzip",
    )
    row = conn.execute("SELECT file_path FROM l1a_raw_file WHERE id = ?", (stored.id,)).fetchone()
    assert row[0] == "l1_raw/dart/company/00126380.json.gz"

    found = store.find("dart", "test.json", request_fingerprint(params))
    assert found is not None
    assert store.load_bytes(found) == body
    assert hashlib.sha256(store.load_bytes(found)).hexdigest() == stored.payload_sha256
    conn.close()


def test_raw_file_store_legacy_absolute_still_loads(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    directory = tmp_path / "abs" / "l1_raw"
    conn = _db()
    store = RawFileStore(conn, data_root)
    body = b"legacy"
    params = {"k": "v"}
    stored = store.save(
        ingestion_run_id=1,
        source="dart",
        endpoint="legacy.json",
        params=params,
        payload=_payload(body, params),
        directory=directory,
        filename="x.json.gz",
        codec="gzip",
    )
    row = conn.execute("SELECT file_path FROM l1a_raw_file WHERE id = ?", (stored.id,)).fetchone()
    assert row[0] == str(directory / "x.json.gz")

    found = store.find("dart", "legacy.json", request_fingerprint(params))
    assert found is not None
    assert store.load_bytes(found) == gzip.decompress((directory / "x.json.gz").read_bytes())
    conn.close()
