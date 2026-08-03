"""KRX Layer 1a: the API's 15 fields survive the trip into layer1a.db intact."""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

import httpx
import pytest

from mystock.db.ingestion.krx import raw
from mystock.db.ingestion.krx.client import (
    ENDPOINTS,
    FIELDS,
    KrxAuthError,
    KrxClient,
    KrxError,
    Market,
    Row,
    params_for,
    parse_rows,
)
from mystock.db.ingestion.krx.load import (
    COLUMNS,
    already_loaded,
    load_day,
    params_json,
)
from mystock.db.storage.connection import open_layer1a

DAY = date(2026, 7, 30)

ROW_A = {
    "BAS_DD": "20260730",
    "ISU_CD": "005930",
    "ISU_NM": "삼성전자",
    "MKT_NM": "KOSPI",
    "SECT_TP_NM": "",          # KOSPI sends empty string, not null
    "TDD_CLSPRC": "70000",
    "CMPPREVDD_PRC": "-500",   # signed
    "FLUC_RT": "-0.71",
    "TDD_OPNPRC": "70500",
    "TDD_HGPRC": "71000",
    "TDD_LWPRC": "69800",
    "ACC_TRDVOL": "12345678",
    "ACC_TRDVAL": "864197460000",
    "MKTCAP": "417900000000000",
    "LIST_SHRS": "5969782550",
}
ROW_B = {**ROW_A, "ISU_CD": "060310", "ISU_NM": "3S", "SECT_TP_NM": "중견기업부"}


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
    market: Market = "KOSPI",
    raw_file: Path | str | None = None,
) -> tuple[int, int]:
    return load_day(
        conn,
        market=market,
        bas_dd=day,
        endpoint=ENDPOINTS[market],
        params=params_for(day),
        rows=rows,
        raw_file=raw_file,
    )


# --- lossless round-trip ---------------------------------------------------


def test_every_api_field_lands_in_its_own_column(conn) -> None:
    _load(conn, [ROW_A])
    stored = conn.execute(f"SELECT {', '.join(COLUMNS)} FROM krx_daily_quote").fetchone()
    for field, column in zip(FIELDS, COLUMNS, strict=True):
        assert stored[column] == ROW_A[field], field


def test_empty_string_is_preserved_not_nulled(conn) -> None:
    """KOSPI sends SECT_TP_NM='' - an empty value is not a missing value."""
    _load(conn, [ROW_A])
    row = conn.execute("SELECT sect_tp_nm FROM krx_daily_quote").fetchone()
    assert row["sect_tp_nm"] == ""
    assert row["sect_tp_nm"] is not None


def test_values_stay_text_never_coerced(conn) -> None:
    """Layer 1a stores what the API sent: no int/float casting, no rounding."""
    _load(conn, [ROW_A])
    row = conn.execute(
        "SELECT typeof(tdd_clsprc) AS t, tdd_clsprc, fluc_rt, cmpprevdd_prc"
        " FROM krx_daily_quote"
    ).fetchone()
    assert row["t"] == "text"
    assert row["tdd_clsprc"] == "70000"
    assert row["fluc_rt"] == "-0.71"
    assert row["cmpprevdd_prc"] == "-500"


def test_absent_field_is_null_and_distinct_from_empty(conn) -> None:
    """A key the API omitted is NULL; a key it sent as '' is ''."""
    partial = {k: v for k, v in ROW_A.items() if k != "ISU_NM"}
    _load(conn, [partial])
    row = conn.execute("SELECT isu_nm, sect_tp_nm FROM krx_daily_quote").fetchone()
    assert row["isu_nm"] is None
    assert row["sect_tp_nm"] == ""


# --- fetch bookkeeping -----------------------------------------------------


def test_non_trading_day_records_a_fetch_with_no_quotes(conn) -> None:
    fetch_id, written = _load(conn, [])
    assert written == 0
    row = conn.execute("SELECT row_count FROM fetch WHERE id = ?", (fetch_id,)).fetchone()
    assert row["row_count"] == 0
    assert conn.execute("SELECT COUNT(*) FROM krx_daily_quote").fetchone()[0] == 0


def test_reload_is_idempotent(conn) -> None:
    """Loading the same day twice leaves one fetch row and one row per issue."""
    first_id, _ = _load(conn, [ROW_A, ROW_B])
    second_id, _ = _load(conn, [ROW_A, ROW_B])
    assert first_id == second_id
    assert conn.execute("SELECT COUNT(*) FROM fetch").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM krx_daily_quote").fetchone()[0] == 2


def test_reload_refreshes_values(conn) -> None:
    """A corrected response overwrites the stored one - the raw file is the archive."""
    _load(conn, [ROW_A])
    _load(conn, [{**ROW_A, "TDD_CLSPRC": "71111"}])
    row = conn.execute("SELECT tdd_clsprc FROM krx_daily_quote").fetchone()
    assert row["tdd_clsprc"] == "71111"


def test_already_loaded_is_the_resume_key(conn) -> None:
    _load(conn, [ROW_A])
    assert already_loaded(conn) == {(ENDPOINTS["KOSPI"], params_json(params_for(DAY)))}


def test_params_json_is_key_sorted(conn) -> None:
    assert params_json({"b": "2", "a": "1"}) == '{"a":"1","b":"2"}'


def test_both_markets_share_a_date_without_collision(conn) -> None:
    _load(conn, [ROW_A], market="KOSPI")
    _load(conn, [{**ROW_B, "MKT_NM": "KOSDAQ"}], market="KOSDAQ")
    assert conn.execute("SELECT COUNT(*) FROM fetch").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM krx_daily_quote").fetchone()[0] == 2


# --- raw files -------------------------------------------------------------


def test_raw_file_round_trips(tmp_path: Path) -> None:
    body = _body([ROW_A])
    path = raw.raw_path(tmp_path, "KOSPI", DAY)
    raw.write(path, body)
    assert path.name == "KOSPI_20260730.json.gz"
    assert raw.read_bytes(path) == body
    assert raw.read_rows(path) == [ROW_A]


def test_market_and_date_recovers_identity_from_filename(tmp_path: Path) -> None:
    path = raw.raw_path(tmp_path, "KOSDAQ", DAY)
    assert raw.market_and_date(path) == ("KOSDAQ", DAY)


def test_raw_write_is_atomic_leaving_no_temp_file(tmp_path: Path) -> None:
    path = raw.raw_path(tmp_path, "KOSPI", DAY)
    raw.write(path, _body([ROW_A]))
    assert [p.name for p in tmp_path.iterdir()] == ["KOSPI_20260730.json.gz"]


def test_reload_from_raw_file_reproduces_the_database(conn, tmp_path: Path) -> None:
    """The raw file is a sufficient archive: L1a is rebuildable from it alone."""
    path = raw.raw_path(tmp_path, "KOSPI", DAY)
    raw.write(path, _body([ROW_A, ROW_B]))
    _load(conn, raw.read_rows(path), raw_file=path)
    stored = conn.execute(
        f"SELECT {', '.join(COLUMNS)} FROM krx_daily_quote ORDER BY isu_cd"
    ).fetchall()
    assert len(stored) == 2
    by_code = {row["isu_cd"]: row for row in stored}
    for record in (ROW_A, ROW_B):
        for field, column in zip(FIELDS, COLUMNS, strict=True):
            assert by_code[record["ISU_CD"]][column] == record[field]


# --- client ----------------------------------------------------------------


def test_parse_rows_keeps_every_field_verbatim() -> None:
    assert parse_rows(_body([ROW_A])) == [ROW_A]


def test_parse_rows_on_non_trading_day() -> None:
    assert parse_rows(b'{"OutBlock_1": []}') == []


def test_parse_rows_rejects_non_json() -> None:
    with pytest.raises(KrxError, match="not JSON"):
        parse_rows(b"<html>nope</html>")


def test_client_sends_auth_header_and_basdd() -> None:
    seen: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("AUTH_KEY")
        seen["path"] = request.url.path
        seen["basDd"] = request.url.params.get("basDd")
        return httpx.Response(200, content=_body([ROW_A]))

    with KrxClient("key", transport=httpx.MockTransport(handler)) as client:
        response = client.fetch_day("KOSPI", DAY)

    assert seen["auth"] == "key"
    path = seen["path"]
    assert path is not None
    assert path.endswith("sto/stk_bydd_trd")
    assert seen["basDd"] == "20260730"
    assert response.rows == [ROW_A]
    assert response.body == _body([ROW_A])


def test_client_401_raises_auth_error_without_retrying() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, json={"respMsg": "Unauthorized API Call"})

    with KrxClient("bad", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(KrxAuthError):
            client.fetch_day("KOSPI", DAY)
    assert calls == 1


def test_client_retries_5xx_then_succeeds() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls < 3:
            return httpx.Response(503)
        return httpx.Response(200, content=_body([ROW_A]))

    with KrxClient("key", max_attempts=3, transport=httpx.MockTransport(handler)) as client:
        assert client.fetch_day("KOSPI", DAY).rows == [ROW_A]
    assert calls == 3


def test_client_gives_up_after_max_attempts() -> None:
    handler = httpx.MockTransport(lambda request: httpx.Response(503))
    with KrxClient("key", max_attempts=2, transport=handler) as client:
        with pytest.raises(KrxError, match="after 2 attempts"):
            client.fetch_day("KOSDAQ", DAY)


def test_kosdaq_uses_its_own_endpoint() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, content=_body([]))

    with KrxClient("key", transport=httpx.MockTransport(handler)) as client:
        client.fetch_day("KOSDAQ", DAY)
    assert seen[0].endswith("sto/ksq_bydd_trd")


# --- schema ----------------------------------------------------------------


def test_schema_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "db" / "layer1a.db"
    open_layer1a(path).close()
    conn = open_layer1a(path)  # applying twice must not raise
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    conn.close()
    assert {"fetch", "krx_daily_quote"} <= tables


def test_quote_columns_are_exactly_the_api_fields(conn) -> None:
    columns = [row[1] for row in conn.execute("PRAGMA table_info(krx_daily_quote)")]
    assert columns == ["fetch_id", *COLUMNS]
    assert COLUMNS == tuple(field.lower() for field in FIELDS)
