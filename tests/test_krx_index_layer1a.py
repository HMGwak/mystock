"""KRX index Layer 1a: idx/*_dd_trd rows survive into krx_index_daily."""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

import httpx
import pytest

from mystock.l1a.krx import raw
from mystock.l1a.krx.client import (
    INDEX_ENDPOINTS,
    INDEX_FIELDS,
    KrxAuthError,
    KrxClient,
    KrxError,
    Market,
    Row,
    params_for,
    parse_rows,
)
from mystock.l1a.krx.index import (
    COLUMNS,
    load_index_day,
    raw_path,
    verify_index_day,
)
from mystock.manage.connection import open_layer1a

DAY = date(2026, 7, 31)

# Field order and value shapes mirror the live 2026-07-31 response: numbers
# carry thousands separators, and header rows send "" for the price fields.
ROW_COMPOSITE = {
    "BAS_DD": "20260731",
    "IDX_CLSS": "KOSPI",
    "IDX_NM": "코스피",
    "CLSPRC_IDX": "6595.45",
    "CMPPREVDD_IDX": "1,001.89",
    "FLUC_RT": "17.91",
    "OPNPRC_IDX": "5657.79",
    "HGPRC_IDX": "6630.77",
    "LWPRC_IDX": "5629.76",
    "ACC_TRDVOL": "433507878",
    "ACC_TRDVAL": "49566123776170",
    "MKTCAP": "5444566525780955",
}
ROW_HEADER = {
    **ROW_COMPOSITE,
    "IDX_NM": "코스피 (외국주포함)",
    "CLSPRC_IDX": "",
    "CMPPREVDD_IDX": "",
    "FLUC_RT": "",
    "OPNPRC_IDX": "",
    "HGPRC_IDX": "",
    "LWPRC_IDX": "",
}
ROW_200 = {**ROW_COMPOSITE, "IDX_NM": "코스피 200", "CLSPRC_IDX": "1,046.81", "FLUC_RT": "19.98"}
ROW_KOSDAQ = {
    **ROW_COMPOSITE,
    "IDX_CLSS": "KOSDAQ",
    "IDX_NM": "코스닥",
    "CLSPRC_IDX": "719.76",
    "FLUC_RT": "11.63",
}


def _body(rows: list[Row]) -> bytes:
    return json.dumps({"OutBlock_1": rows}, ensure_ascii=False).encode()


@pytest.fixture
def conn(tmp_path: Path):
    connection = open_layer1a(tmp_path / "db" / "layer1a.db")
    yield connection
    connection.close()


def _load(
    conn: sqlite3.Connection,
    rows: list[Row],
    day: date = DAY,
    index: Market = "KOSPI",
    raw_file: Path | str | None = None,
) -> tuple[int, int]:
    return load_index_day(
        conn,
        index=index,
        bas_dd=day,
        endpoint=INDEX_ENDPOINTS[index],
        params=params_for(day),
        rows=rows,
        raw_file=raw_file,
    )


# --- typed projection ------------------------------------------------------


def test_identity_fields_stay_text_verbatim(conn) -> None:
    _load(conn, [ROW_COMPOSITE])
    row = conn.execute(
        "SELECT bas_dd, idx_clss, idx_nm FROM krx_index_daily"
    ).fetchone()
    assert row["bas_dd"] == "20260731"
    assert row["idx_clss"] == "KOSPI"
    assert row["idx_nm"] == "코스피"


def test_close_and_fluctuation_are_real_with_commas_stripped(conn) -> None:
    """The one sanctioned interpretation: '1,046.81' -> 1046.81 REAL."""
    _load(conn, [ROW_COMPOSITE, ROW_200])
    rows = {
        row["idx_nm"]: row
        for row in conn.execute(
            "SELECT idx_nm, typeof(close_price) AS t, close_price, fluctuation_rate"
            " FROM krx_index_daily"
        )
    }
    assert rows["코스피"]["t"] == "real"
    assert rows["코스피"]["close_price"] == 6595.45
    assert rows["코스피"]["fluctuation_rate"] == 17.91
    assert rows["코스피 200"]["close_price"] == 1046.81


def test_empty_price_is_null_never_zero(conn) -> None:
    """Header rows like '코스피 (외국주포함)' send '' - stored as NULL."""
    _load(conn, [ROW_HEADER])
    row = conn.execute(
        "SELECT close_price, fluctuation_rate FROM krx_index_daily"
    ).fetchone()
    assert row["close_price"] is None
    assert row["fluctuation_rate"] is None


def test_all_returned_rows_are_stored_not_just_the_composite(conn) -> None:
    _load(conn, [ROW_HEADER, ROW_COMPOSITE, ROW_200])
    names = {
        row["idx_nm"] for row in conn.execute("SELECT idx_nm FROM krx_index_daily")
    }
    assert names == {"코스피 (외국주포함)", "코스피", "코스피 200"}


# --- fetch bookkeeping -----------------------------------------------------


def test_non_trading_day_records_a_fetch_with_no_rows(conn) -> None:
    fetch_id, written = _load(conn, [])
    assert written == 0
    row = conn.execute("SELECT row_count FROM fetch WHERE id = ?", (fetch_id,)).fetchone()
    assert row["row_count"] == 0
    assert conn.execute("SELECT COUNT(*) FROM krx_index_daily").fetchone()[0] == 0


def test_reload_is_idempotent(conn) -> None:
    """Loading the same index-day twice leaves one fetch row and one row per index."""
    first_id, _ = _load(conn, [ROW_COMPOSITE, ROW_200])
    second_id, _ = _load(conn, [ROW_COMPOSITE, ROW_200])
    assert first_id == second_id
    assert conn.execute("SELECT COUNT(*) FROM fetch").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM krx_index_daily").fetchone()[0] == 2


def test_reload_refreshes_values(conn) -> None:
    """A corrected response overwrites the stored one - the raw file is the archive."""
    _load(conn, [ROW_COMPOSITE])
    _load(conn, [{**ROW_COMPOSITE, "CLSPRC_IDX": "6600.00"}])
    row = conn.execute("SELECT close_price FROM krx_index_daily").fetchone()
    assert row["close_price"] == 6600.00


def test_both_indices_share_a_date_without_collision(conn) -> None:
    _load(conn, [ROW_COMPOSITE], index="KOSPI")
    _load(conn, [ROW_KOSDAQ], index="KOSDAQ")
    assert conn.execute("SELECT COUNT(*) FROM fetch").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM krx_index_daily").fetchone()[0] == 2


# --- verification ----------------------------------------------------------


def test_verify_passes_right_after_load(conn) -> None:
    rows = [ROW_HEADER, ROW_COMPOSITE, ROW_200]
    _load(conn, rows)
    assert verify_index_day(conn, "KOSPI", DAY, rows) == []


def test_verify_passes_on_a_non_trading_day(conn) -> None:
    _load(conn, [])
    assert verify_index_day(conn, "KOSPI", DAY, []) == []


def test_verify_flags_a_row_missing_from_db(conn) -> None:
    _load(conn, [ROW_COMPOSITE])
    problems = verify_index_day(conn, "KOSPI", DAY, [ROW_COMPOSITE, ROW_200])
    assert len(problems) == 1
    assert "코스피 200" in problems[0]


def test_verify_flags_a_tampered_value(conn) -> None:
    _load(conn, [ROW_COMPOSITE])
    conn.execute("UPDATE krx_index_daily SET close_price = 1.0 WHERE idx_nm = '코스피'")
    problems = verify_index_day(conn, "KOSPI", DAY, [ROW_COMPOSITE])
    assert len(problems) == 1
    assert "CLSPRC_IDX" in problems[0]


def test_verify_ignores_the_other_index_same_day(conn) -> None:
    """Both indices share bas_dd; verifying KOSPI must not flag KOSDAQ rows."""
    _load(conn, [ROW_COMPOSITE], index="KOSPI")
    _load(conn, [ROW_KOSDAQ], index="KOSDAQ")
    assert verify_index_day(conn, "KOSPI", DAY, [ROW_COMPOSITE]) == []
    assert verify_index_day(conn, "KOSDAQ", DAY, [ROW_KOSDAQ]) == []


# --- raw files -------------------------------------------------------------


def test_raw_path_uses_the_idx_prefix(tmp_path: Path) -> None:
    path = raw_path(tmp_path, "KOSPI", DAY)
    assert path.name == "IDX_KOSPI_20260731.json.gz"


def test_raw_file_round_trips_through_the_shared_gzip_format(tmp_path: Path) -> None:
    body = _body([ROW_COMPOSITE])
    path = raw_path(tmp_path, "KOSDAQ", DAY)
    raw.write(path, body)
    assert raw.read_bytes(path) == body
    assert raw.read_rows(path) == [ROW_COMPOSITE]


def test_reload_from_raw_file_reproduces_the_database(conn, tmp_path: Path) -> None:
    """The raw file is a sufficient archive: the table is rebuildable from it."""
    path = raw_path(tmp_path, "KOSPI", DAY)
    raw.write(path, _body([ROW_HEADER, ROW_COMPOSITE]))
    _load(conn, raw.read_rows(path), raw_file=path)
    stored = conn.execute(
        "SELECT idx_nm, close_price FROM krx_index_daily ORDER BY idx_nm"
    ).fetchall()
    assert [(row["idx_nm"], row["close_price"]) for row in stored] == [
        ("코스피", 6595.45),
        ("코스피 (외국주포함)", None),
    ]


# --- client ----------------------------------------------------------------


def test_index_fields_match_the_live_response_vocabulary() -> None:
    assert INDEX_FIELDS == tuple(ROW_COMPOSITE.keys())


def test_fetch_index_sends_auth_header_and_basdd() -> None:
    seen: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("AUTH_KEY")
        seen["path"] = request.url.path
        seen["basDd"] = request.url.params.get("basDd")
        return httpx.Response(200, content=_body([ROW_COMPOSITE]))

    with KrxClient("key", transport=httpx.MockTransport(handler)) as client:
        response = client.fetch_index("KOSPI", DAY)

    assert seen["auth"] == "key"
    path = seen["path"]
    assert path is not None
    assert path.endswith("idx/kospi_dd_trd")
    assert seen["basDd"] == "20260731"
    assert response.rows == [ROW_COMPOSITE]
    assert response.body == _body([ROW_COMPOSITE])


def test_fetch_index_kosdaq_uses_its_own_endpoint() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, content=_body([]))

    with KrxClient("key", transport=httpx.MockTransport(handler)) as client:
        client.fetch_index("KOSDAQ", DAY)
    assert seen[0].endswith("idx/kosdaq_dd_trd")


def test_fetch_index_401_raises_auth_error_without_retrying() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, json={"respMsg": "Unauthorized API Call"})

    with KrxClient("bad", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(KrxAuthError):
            client.fetch_index("KOSPI", DAY)
    assert calls == 1


def test_fetch_index_retries_5xx_then_succeeds() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls < 2:
            return httpx.Response(503)
        return httpx.Response(200, content=_body([ROW_COMPOSITE]))

    with KrxClient("key", max_attempts=3, transport=httpx.MockTransport(handler)) as client:
        assert client.fetch_index("KOSPI", DAY).rows == [ROW_COMPOSITE]
    assert calls == 2


def test_fetch_index_non_trading_day_is_empty_not_an_error() -> None:
    handler = httpx.MockTransport(lambda request: httpx.Response(200, content=_body([])))
    with KrxClient("key", transport=handler) as client:
        assert client.fetch_index("KOSPI", DAY).rows == []


def test_parse_rows_rejects_garbage_for_index_too() -> None:
    with pytest.raises(KrxError, match="not JSON"):
        parse_rows(b"<html>nope</html>")


# --- schema ----------------------------------------------------------------


def test_index_table_exists_alongside_quotes(conn) -> None:
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {"fetch", "krx_daily_quote", "krx_index_daily"} <= tables


def test_index_columns_are_exactly_the_projection(conn) -> None:
    columns = [row[1] for row in conn.execute("PRAGMA table_info(krx_index_daily)")]
    assert columns == ["fetch_id", *COLUMNS]
    assert COLUMNS == ("bas_dd", "idx_clss", "idx_nm", "close_price", "fluctuation_rate")


def test_index_fetch_references_the_ledger(conn) -> None:
    fetch_id, _ = _load(conn, [ROW_COMPOSITE])
    row = conn.execute(
        "SELECT fetch_id, endpoint FROM krx_index_daily JOIN fetch ON fetch.id = fetch_id"
    ).fetchone()
    assert row["fetch_id"] == fetch_id
    assert row["endpoint"] == "idx/kospi_dd_trd"
