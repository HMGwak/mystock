"""Shared helpers for split test files that would otherwise duplicate setup.

- KRX: ``test_krx_client.py`` (adapter) and ``test_krx_normalize.py``
  (normalization + resume) both seed a tmp schema DB and fetch/persist the
  same sample fixtures.
- storage: ``test_schema_versions.py`` and ``test_database.py`` both assert
  against the full expected table set produced by a fresh migration.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

import httpx
import pytest

from mystock.db.ingestion.krx import KrxOpenApiClient, krx_file_path, persist_krx_fetch
from mystock.db.storage.database import connect
from mystock.db.storage.schema import apply_schema

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "krx"
DAY = date(2026, 7, 29)
T0 = "2026-07-30T01:00:00.000+00:00"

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


@pytest.fixture
def db_conn(tmp_path: Path):
    conn = connect(tmp_path / "db" / "mystock.db")
    apply_schema(conn)
    yield conn
    conn.close()


def _fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _mock_client(responder) -> KrxOpenApiClient:
    return KrxOpenApiClient("test-key", transport=httpx.MockTransport(responder))


def _add_security(conn, code: str, name: str, market: str) -> int:
    cursor = conn.execute(
        "INSERT INTO l1b_security ("
        " corporation_id, stock_code, security_name, market, listed_shares_text, created_at"
        " ) VALUES (NULL, ?, ?, ?, NULL, ?)",
        (code, name, market, T0),
    )
    return cursor.lastrowid


def _seed_securities(conn) -> dict[str, int]:
    ids = {
        "005930": _add_security(conn, "005930", "삼성전자", "KOSPI"),
        "000660": _add_security(conn, "000660", "SK하이닉스", "KOSPI"),
        "035720": _add_security(conn, "035720", "카카오", "KOSDAQ"),
    }
    conn.commit()
    return ids


def _price_row(conn, security_id: int, day: date = DAY):
    keys = (
        "open_text high_text low_text close_text volume_text amount_text"
        " marcap_text listed_shares_text source"
    ).split()
    row = conn.execute(
        f"SELECT {', '.join(keys)} FROM l1b_price_daily"
        " WHERE security_id = ? AND trade_date = ?",
        (security_id, day.isoformat()),
    ).fetchone()
    return dict(zip(keys, row, strict=True)) if row is not None else None


def _persist_kospi(conn, tmp_path: Path):
    """Fetch+persist the KOSPI fixture via MockTransport (one network 'call')."""
    calls: list[httpx.Request] = []

    def responder(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, content=_fixture_bytes("krx_kospi_sample.json"))

    with _mock_client(responder) as client:
        fetch = client.fetch_bydd("KOSPI", DAY)
    raw_id = persist_krx_fetch(
        conn, fetch, file_path=krx_file_path(tmp_path / "krx", "KOSPI", DAY)
    )
    return fetch, raw_id, calls
