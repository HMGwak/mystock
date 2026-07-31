"""Raw-file path portability: relative storage + resolution."""

from __future__ import annotations

import gzip
import hashlib
import sqlite3
from pathlib import Path

import pytest

from mystock.db.ingestion.dart import FetchedPayload, RawFileStore, request_fingerprint
from mystock.db.storage.paths import resolve_stored_path, stored_path_text
from mystock.db.storage.schema import apply_schema


def test_stored_path_text_relative_under_data_root(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    target = data_root / "l1_raw" / "dart" / "company" / "00126380.json.gz"
    assert stored_path_text(target, data_root) == "l1_raw/dart/company/00126380.json.gz"


def test_stored_path_text_rejects_absolute_outside_data_root(tmp_path: Path) -> None:
    """An absolute path outside data_root is unportable: refuse, do not store it."""
    data_root = tmp_path / "data"
    outside = tmp_path / "elsewhere" / "x.json.gz"
    with pytest.raises(ValueError, match="must live under data_root"):
        stored_path_text(outside, data_root)
    # data_root=None gives no basis to relativize; test-only escape hatch.
    assert stored_path_text(outside, None) == str(outside)


def test_stored_path_text_passes_through_relative(tmp_path: Path) -> None:
    """Already-relative paths are portable as-is, with or without a data_root."""
    assert stored_path_text(Path("l1_raw/dart/x.json.gz"), tmp_path / "data") == (
        "l1_raw/dart/x.json.gz"
    )
    assert stored_path_text(Path("l1_raw/dart/x.json.gz"), None) == "l1_raw/dart/x.json.gz"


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


def test_raw_file_store_refuses_to_write_outside_data_root(tmp_path: Path) -> None:
    """Writing outside data_root would need an absolute row: refuse instead."""
    data_root = tmp_path / "data"
    directory = tmp_path / "abs" / "l1_raw"
    conn = _db()
    store = RawFileStore(conn, data_root)
    params = {"k": "v"}
    with pytest.raises(ValueError, match="must live under data_root"):
        store.save(
            ingestion_run_id=1,
            source="dart",
            endpoint="legacy.json",
            params=params,
            payload=_payload(b"legacy", params),
            directory=directory,
            filename="x.json.gz",
            codec="gzip",
        )
    assert conn.execute("SELECT COUNT(*) FROM l1a_raw_file").fetchone()[0] == 0
    conn.close()


def test_legacy_absolute_row_still_loads(tmp_path: Path) -> None:
    """Rows written before the guard existed hold absolute paths; reads must work."""
    data_root = tmp_path / "data"
    directory = tmp_path / "abs" / "l1_raw"
    directory.mkdir(parents=True)
    body = b"legacy"
    (directory / "x.json.gz").write_bytes(gzip.compress(body))

    conn = _db()  # already holds l1a_ingestion_run id=1
    params = {"k": "v"}
    conn.execute(
        "INSERT INTO l1a_raw_file (ingestion_run_id, source, endpoint, request_fingerprint,"
        " request_json, requested_at, received_at, http_status, storage_codec, file_path,"
        " payload_sha256) VALUES (1, 'dart', 'legacy.json', ?, '{}',"
        " '2026-01-01T00:00:00.000Z', '2026-01-01T00:00:00.000Z', 200, 'gzip', ?, ?)",
        (
            request_fingerprint(params),
            str(directory / "x.json.gz"),
            hashlib.sha256(body).hexdigest(),
        ),
    )
    conn.commit()

    store = RawFileStore(conn, data_root)
    found = store.find("dart", "legacy.json", request_fingerprint(params))
    assert found is not None
    assert store.load_bytes(found) == body
    conn.close()
