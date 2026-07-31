"""KRX OpenAPI adapter tests (fetch_bydd, auth/retry behavior).

Fixtures are JSON response bodies under tests/fixtures/krx/; httpx is driven
through MockTransport so no real network is ever touched.
"""

import gzip
import hashlib

import httpx
import pytest

from mystock.db.ingestion.krx import KrxApiError, KrxAuthError, krx_file_path
from tests.unit.conftest import DAY, _fixture_bytes, _mock_client, _persist_kospi


def test_fetch_bydd_parses_fixture_and_preserves_raw(db_conn, tmp_path):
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
