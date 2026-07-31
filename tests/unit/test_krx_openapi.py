"""KRX OpenAPI adapter + normalization tests.

Fixtures are JSON response bodies under tests/fixtures/raw/; httpx is driven
through MockTransport so no real network is ever touched (the resume test
asserts zero transport calls).
"""

import gzip
import hashlib
from datetime import date
from pathlib import Path

import httpx
import pytest

from mystock.ingestion.krx_openapi import (
    KrxApiError,
    KrxAuthError,
    KrxOpenApiClient,
    ingested_fingerprints,
    krx_file_path,
    persist_krx_fetch,
    request_fingerprint,
)
from mystock.ingestion.normalize_krx import NORMALIZER_VERSION, normalize_krx_bydd
from mystock.storage.database import connect
from mystock.storage.migrations import migrate

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "raw"
DAY = date(2026, 7, 29)
T0 = "2026-07-30T01:00:00.000+00:00"


@pytest.fixture
def db_conn(tmp_path: Path):
    conn = connect(tmp_path / "db" / "mystock.db")
    migrate(conn)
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


# --- adapter ---------------------------------------------------------------------


def test_fetch_bydd_parses_fixture_and_preserves_raw(db_conn, tmp_path: Path):
    fetch, raw_id, calls = _persist_kospi(db_conn, tmp_path)
    assert len(calls) == 1
    assert calls[0].headers["AUTH_KEY"] == "test-key"
    assert calls[0].url.params["basDd"] == "20260729"
    assert fetch.endpoint == "krx.sto/stk_bydd_trd"
    assert fetch.request_fingerprint == "krx:bydd:KOSPI:20260729"
    assert len(fetch.rows) == 2
    samsung = fetch.rows[0]
    assert samsung["TDD_CLSPRC"] == "208500"
    assert samsung["MKTCAP"] == "1218949089768000"
    assert samsung["LIST_SHRS"] == "5846278608"
    # raw preservation: gzip file + l1a_raw_file row with the pre-gzip sha256
    path = krx_file_path(tmp_path / "krx", "KOSPI", DAY)
    assert gzip.decompress(path.read_bytes()) == fetch.payload_bytes
    row = db_conn.execute(
        "SELECT source, storage_codec, payload_sha256 FROM l1a_raw_file WHERE id = ?",
        (int(raw_id),),
    ).fetchone()
    assert row[0] == "krx"
    assert row[1] == "gzip"
    assert row[2] == hashlib.sha256(fetch.payload_bytes).hexdigest()


def test_401_raises_auth_error_without_retry():
    calls = 0

    def responder(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, json={"respMsg": "Unauthorized API Call"})

    with _mock_client(responder) as client:
        with pytest.raises(KrxAuthError, match="401"):
            client.fetch_bydd("KOSPI", DAY)
    assert calls == 1


def test_5xx_is_retried_then_raises():
    calls = 0

    def responder(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503, text="upstream")

    with _mock_client(responder) as client:
        with pytest.raises(KrxApiError, match="failed after 3 attempts"):
            client.fetch_bydd("KOSDAQ", DAY)
    assert calls == 3


def test_5xx_recovers_on_retry():
    calls = 0

    def responder(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(500, text="boom")
        return httpx.Response(200, content=_fixture_bytes("krx_ksdaq_sample.json"))

    with _mock_client(responder) as client:
        fetch = client.fetch_bydd("KOSDAQ", DAY)
    assert calls == 2
    assert len(fetch.rows) == 2


# --- normalization -----------------------------------------------------------------


def test_normalize_inserts_new_rows_fully(db_conn, tmp_path: Path):
    ids = _seed_securities(db_conn)
    fetch, raw_id, _ = _persist_kospi(db_conn, tmp_path)
    result = normalize_krx_bydd(db_conn, raw_id, DAY, fetch.rows)
    assert result.inserted_rows == 2
    assert result.null_filled_rows == 0
    assert _price_row(db_conn, ids["005930"]) == {
        "open_text": "207000",
        "high_text": "209500",
        "low_text": "206000",
        "close_text": "208500",
        "volume_text": "12345678",
        "amount_text": "2573016300000",
        "marcap_text": "1218949089768000",
        "listed_shares_text": "5846278608",
        "source": "krx",
    }


def test_normalize_null_fills_existing_fdr_row_only(db_conn, tmp_path: Path):
    ids = _seed_securities(db_conn)
    # FDR-style pre-existing row: close/volume set, marcap/amount/open NULL.
    db_conn.execute(
        "INSERT INTO l1b_price_daily ("
        " security_id, trade_date, open_text, high_text, low_text, close_text,"
        " volume_text, amount_text, marcap_text, listed_shares_text, source,"
        " first_ingested_at"
        " ) VALUES (?, ?, NULL, NULL, NULL, '208000', '999', NULL, NULL, NULL, 'fdr', ?)",
        (ids["005930"], DAY.isoformat(), T0),
    )
    db_conn.commit()
    fetch, raw_id, _ = _persist_kospi(db_conn, tmp_path)
    result = normalize_krx_bydd(db_conn, raw_id, DAY, fetch.rows)
    assert result.inserted_rows == 1  # SK하이닉스 is new
    assert result.null_filled_rows == 1
    row = _price_row(db_conn, ids["005930"])
    assert row["close_text"] == "208000"  # FDR value untouched
    assert row["volume_text"] == "999"  # non-NULL volume untouched
    assert row["marcap_text"] == "1218949089768000"  # NULL-filled
    assert row["listed_shares_text"] == "5846278608"
    assert row["amount_text"] == "2573016300000"
    assert row["open_text"] == "207000"  # NULL open filled too
    assert row["source"] == "fdr"  # provenance preserved


def test_isu_cd_suffix_matching_including_leading_zeros(db_conn, tmp_path: Path):
    ids = _seed_securities(db_conn)

    def responder(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_fixture_bytes("krx_ksdaq_sample.json"))

    with _mock_client(responder) as client:
        fetch = client.fetch_bydd("KOSDAQ", DAY)
    raw_id = persist_krx_fetch(
        db_conn, fetch, file_path=krx_file_path(tmp_path / "krx", "KOSDAQ", DAY)
    )
    result = normalize_krx_bydd(db_conn, raw_id, DAY, fetch.rows)
    # bare "035720" (leading-zero code) matched; unknown ISIN flagged + skipped
    assert result.inserted_rows == 1
    assert any(flag.startswith("unknown_isu_cd") for flag in result.flags)
    row = _price_row(db_conn, ids["035720"])
    assert row["close_text"] == "61000"
    assert row["marcap_text"] == "27066234299000"
    # The ISIN-form path (KR7005930003 -> 005930) is covered by the KOSPI
    # fixture in the two tests above.


def test_renormalize_same_raw_is_noop(db_conn, tmp_path: Path):
    ids = _seed_securities(db_conn)
    fetch, raw_id, _ = _persist_kospi(db_conn, tmp_path)
    first = normalize_krx_bydd(db_conn, raw_id, DAY, fetch.rows)
    second = normalize_krx_bydd(db_conn, raw_id, DAY, fetch.rows)
    assert not first.skipped and second.skipped
    assert second.inserted_rows == first.inserted_rows
    runs = db_conn.execute(
        "SELECT COUNT(*) FROM l1a_normalization_run"
        " WHERE raw_file_id = ? AND normalizer_version = ?",
        (int(raw_id), NORMALIZER_VERSION),
    ).fetchone()[0]
    assert runs == 1
    assert _price_row(db_conn, ids["005930"])["close_text"] == "208500"


# --- resume ------------------------------------------------------------------------


def test_resume_cache_skips_ingested_day_with_zero_network_calls(db_conn, tmp_path: Path):
    _, _, calls = _persist_kospi(db_conn, tmp_path)
    assert len(calls) == 1
    known = ingested_fingerprints(db_conn)
    fingerprint = request_fingerprint("KOSPI", DAY)
    assert fingerprint in known

    # A resume pass over the same day must not touch the network at all.
    def fail_on_call(request: httpx.Request) -> httpx.Response:
        raise AssertionError("network call on an already-ingested day")

    attempted = 0
    with _mock_client(fail_on_call) as client:
        if fingerprint not in ingested_fingerprints(db_conn):  # the CLI's skip check
            client.fetch_bydd("KOSPI", DAY)
            attempted += 1
    assert attempted == 0
    # fingerprints are per (market, day): KOSDAQ for the same day is still pending
    assert request_fingerprint("KOSDAQ", DAY) not in known
