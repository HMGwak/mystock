"""KRX bydd normalization + resume-cache tests.

Fixtures are JSON response bodies under tests/fixtures/krx/; httpx is driven
through MockTransport so no real network is ever touched (the resume test
asserts zero transport calls).
"""

import httpx

from mystock.db.ingestion.krx import (
    NORMALIZER_VERSION,
    ingested_fingerprints,
    krx_file_path,
    normalize_krx_bydd,
    persist_krx_fetch,
    request_fingerprint,
)
from tests.unit.conftest import (
    DAY,
    _fixture_bytes,
    _mock_client,
    _persist_kospi,
    _price_row,
    _seed_securities,
)


def test_normalize_inserts_new_rows_fully(db_conn, tmp_path):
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


def test_normalize_null_fills_existing_partial_row_only(db_conn, tmp_path):
    ids = _seed_securities(db_conn)
    # Defensive case: a pre-existing partial row, close/volume set,
    # marcap/amount/open NULL (normalize_krx_bydd never revisits an
    # already-normalized raw file in normal operation; this exercises the
    # NULL-fill branch directly).
    db_conn.execute(
        "INSERT INTO l1b_price_daily ("
        " security_id, trade_date, open_text, high_text, low_text, close_text,"
        " volume_text, amount_text, marcap_text, listed_shares_text, source,"
        " first_ingested_at"
        " ) VALUES (?, ?, NULL, NULL, NULL, '208000', '999', NULL, NULL, NULL, 'other', ?)",
        (ids["005930"], DAY.isoformat(), "2026-07-30T01:00:00.000+00:00"),
    )
    db_conn.commit()
    fetch, raw_id, _ = _persist_kospi(db_conn, tmp_path)
    result = normalize_krx_bydd(db_conn, raw_id, DAY, fetch.rows)
    assert result.inserted_rows == 1  # SK하이닉스 is new
    assert result.null_filled_rows == 1
    row = _price_row(db_conn, ids["005930"])
    assert row["close_text"] == "208000"  # pre-existing value untouched
    assert row["volume_text"] == "999"  # non-NULL volume untouched
    assert row["marcap_text"] == "1218949089768000"  # NULL-filled
    assert row["listed_shares_text"] == "5846278608"
    assert row["amount_text"] == "2573016300000"
    assert row["open_text"] == "207000"  # NULL open filled too
    assert row["source"] == "other"  # provenance preserved


def test_isu_cd_suffix_matching_including_leading_zeros(db_conn, tmp_path):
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
    # fixture in test_krx_client.py.


def test_renormalize_same_raw_is_noop(db_conn, tmp_path):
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


def test_resume_cache_skips_ingested_day_with_zero_network_calls(db_conn, tmp_path):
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
