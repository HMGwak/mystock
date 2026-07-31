"""Integration coverage for financial ingestion using httpx.MockTransport only."""

import json
import sqlite3
from collections.abc import Callable
from datetime import date
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from mystock.config import Settings
from mystock.ingestion.dart import DartClient, RawFileStore
from mystock.ingestion.normalize_dart import FinancialNormalizeError
from mystock.ingestion.service import ingest_dart_report
from mystock.storage.database import connect
from mystock.storage.migrations import migrate

API_KEY = "integration-test-key-not-real"
CORP_CODE = "00126380"
FIXED_DAY = date(2026, 7, 30)
ANNUAL = (
    Path(__file__).parents[1] / "fixtures" / "raw" / "dart_fnltt_annual_11011.json"
).read_bytes()
NO_DATA = json.dumps(
    {"status": "013", "message": "조회된 데이타가 없습니다."}, ensure_ascii=False
).encode()


class FinancialRouter:
    """Route financial requests by fs_div and retain every request."""

    def __init__(self, responses: dict[str, bytes]) -> None:
        self.responses = responses
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.url.path == "/api/fnlttSinglAcntAll.json"
        scope = request.url.params["fs_div"]
        return httpx.Response(200, content=self.responses[scope])


def _settings(tmp_path: Path) -> Settings:
    data_root = tmp_path / "data"
    raw_root = data_root / "l1_raw"
    return Settings(
        dart_api_key=SecretStr(API_KEY),
        data_root=data_root,
        db_path=data_root / "db" / "mystock.db",
        l1_raw_dir=raw_root,
        l1_dart_corplist_dir=raw_root / "dart" / "corplist",
        l1_dart_financials_dir=raw_root / "dart" / "financials",
        l1_dart_filings_dir=raw_root / "dart" / "filings",
        l1_dart_company_dir=raw_root / "dart" / "company",
        l1_market_snapshots_dir=raw_root / "market" / "snapshots",
        l1_market_ohlcv_dir=raw_root / "market" / "ohlcv",
    )


def _seed_corporation(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO l1b_corporation (corp_code, corp_name, created_at) VALUES (?, ?, ?)",
        (CORP_CODE, "테스트기업", "2026-07-30T00:00:00.000Z"),
    )
    conn.commit()


@pytest.fixture
def db_conn(tmp_path: Path):
    conn = connect(tmp_path / "db" / "mystock.db")
    migrate(conn)
    _seed_corporation(conn)
    yield conn
    conn.close()


def _client(router: Callable[[httpx.Request], httpx.Response]) -> DartClient:
    return DartClient(
        API_KEY,
        transport=httpx.MockTransport(router),
        sleep=lambda _seconds: None,
    )


def _ingest(
    conn: sqlite3.Connection,
    tmp_path: Path,
    router: FinancialRouter,
    *,
    revision_token: str | None = None,
):
    settings = _settings(tmp_path)
    client = _client(router)
    try:
        return ingest_dart_report(
            conn,
            client,
            RawFileStore(conn),
            settings,
            corp_code=CORP_CODE,
            bsns_year="2025",
            reprt_code="11011",
            revision_token=revision_token,
            today=FIXED_DAY,
        )
    finally:
        client.close()


def test_cfs_013_falls_back_to_ofs_and_never_mixes_scope(
    db_conn: sqlite3.Connection, tmp_path: Path
) -> None:
    router = FinancialRouter({"CFS": NO_DATA, "OFS": ANNUAL})

    result = _ingest(db_conn, tmp_path, router)

    assert result.outcome == "data"
    assert result.scope == "OFS"
    assert result.fetched == 2
    assert [request.url.params["fs_div"] for request in router.requests] == ["CFS", "OFS"]
    assert db_conn.execute(
        "SELECT statement_scope FROM l1b_filing WHERE id = ?", (result.filing_id,)
    ).fetchone()[0] == "OFS"
    assert db_conn.execute(
        "SELECT DISTINCT statement_scope FROM l1b_account_value"
    ).fetchall() == [("OFS",)]
    assert db_conn.execute("SELECT COUNT(*) FROM l1b_account_value").fetchone()[0] == 45
    assert db_conn.execute(
        "SELECT r.vendor_status, n.outcome FROM l1a_raw_file r"
        " JOIN l1a_normalization_run n ON n.raw_file_id = r.id ORDER BY r.id"
    ).fetchall() == [("013", "no_data"), ("000", "data")]


def test_cfs_and_ofs_013_is_no_data_not_exception(
    db_conn: sqlite3.Connection, tmp_path: Path
) -> None:
    router = FinancialRouter({"CFS": NO_DATA, "OFS": NO_DATA})

    result = _ingest(db_conn, tmp_path, router, revision_token="20250000000001")

    assert result.outcome == "no_data"
    assert result.scope is None
    assert result.filing_id is None
    assert result.fetched == 2
    assert db_conn.execute("SELECT COUNT(*) FROM l1b_filing").fetchone()[0] == 0
    assert db_conn.execute(
        "SELECT outcome FROM l1a_normalization_run ORDER BY raw_file_id"
    ).fetchall() == [("no_data",), ("no_data",)]
    # Both absent scopes belong to the discovered cache generation.
    assert db_conn.execute(
        "SELECT DISTINCT revision_token FROM l1a_raw_file"
    ).fetchall() == [("20250000000001",)]


def test_cache_hit_uses_revision_token_without_network_or_duplicate_rows(
    db_conn: sqlite3.Connection, tmp_path: Path
) -> None:
    token = "20260407001234"
    router = FinancialRouter({"CFS": ANNUAL})

    first = _ingest(db_conn, tmp_path, router, revision_token=token)
    counts_after_first = {
        table: db_conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in (
            "l1a_raw_file",
            "l1a_normalization_run",
            "l1b_filing",
            "l1b_report_period",
            "l1b_account_value",
        )
    }
    second = _ingest(db_conn, tmp_path, router, revision_token=token)

    assert first.outcome == second.outcome == "data"
    assert second.from_cache is True
    assert second.fetched == 0 and second.cached == 1
    assert len(router.requests) == 1
    assert {
        table: db_conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in counts_after_first
    } == counts_after_first
    assert db_conn.execute(
        "SELECT revision_token FROM l1a_raw_file"
    ).fetchone()[0] == token


def test_normalization_failure_records_error_and_keeps_raw(
    db_conn: sqlite3.Connection, tmp_path: Path
) -> None:
    malformed = json.dumps({"status": "000", "message": "정상"}).encode()
    router = FinancialRouter({"CFS": malformed})

    with pytest.raises(FinancialNormalizeError, match="no 'list' key"):
        _ingest(db_conn, tmp_path, router)

    file_path, outcome = db_conn.execute(
        "SELECT r.file_path, n.outcome FROM l1a_raw_file r"
        " JOIN l1a_normalization_run n ON n.raw_file_id = r.id"
    ).fetchone()
    assert outcome == "error"
    assert Path(file_path).exists()
    assert db_conn.execute("SELECT COUNT(*) FROM l1b_filing").fetchone()[0] == 0
