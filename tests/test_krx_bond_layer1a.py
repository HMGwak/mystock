"""KRX bond-yield Layer 1a: bon/kts_bydd_trd rows survive into krx_bond_daily."""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

import httpx
import pytest

from mystock.l1a.krx import raw
from mystock.l1a.krx.bond import (
    COLUMNS,
    load_bond_day,
    raw_path,
    verify_bond_day,
)
from mystock.l1a.krx.client import (
    BOND_ENDPOINT,
    BOND_FIELDS,
    INDEX_ENDPOINTS,
    KrxAuthError,
    KrxClient,
    KrxError,
    Row,
    params_for,
    parse_rows,
)
from mystock.l1a.krx.index import load_index_day
from mystock.manage.connection import open_layer1a

DAY = date(2026, 7, 31)

# Field order and value shapes mirror the live response: prices carry
# thousands separators, yields are plain decimals, and an issue with no
# trades sends "" for the price/yield fields.
ROW_KTB_3Y = {
    "BAS_DD": "20260731",
    "MKT_NM": "국채전문유통시장",
    "ISU_CD": "KR103502GA38",
    "ISU_NM": "국고03250-2910(24-5)",
    "BND_EXP_TP_NM": "국고채권",
    "GOVBND_ISU_TP_NM": "국고채권",
    "CLSPRC": "10,077.80",
    "CMPPREVDD_PRC": "26.00",
    "CLSPRC_YD": "3.147",
    "OPNPRC": "10,055.00",
    "OPNPRC_YD": "3.172",
    "HGPRC": "10,080.00",
    "HGPRC_YD": "3.146",
    "LWPRC": "10,050.00",
    "LWPRC_YD": "3.175",
    "ACC_TRDVOL": "125673000000",
    "ACC_TRDVAL": "12663234580000",
}
ROW_KTB_10Y = {
    **ROW_KTB_3Y,
    "ISU_CD": "KR103502G9C1",
    "ISU_NM": "국고04000-3512(25-2)",
    "CLSPRC": "10,551.12",
    "CLSPRC_YD": "3.412",
}
ROW_NO_TRADE = {
    **ROW_KTB_3Y,
    "ISU_CD": "KR103501G4A7",
    "ISU_NM": "국고01250-3006(20-4)",
    "CLSPRC": "",
    "CMPPREVDD_PRC": "",
    "CLSPRC_YD": "",
    "OPNPRC": "",
    "OPNPRC_YD": "",
    "HGPRC": "",
    "HGPRC_YD": "",
    "LWPRC": "",
    "LWPRC_YD": "",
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
    raw_file: Path | str | None = None,
) -> tuple[int, int]:
    return load_bond_day(
        conn,
        bas_dd=day,
        endpoint=BOND_ENDPOINT,
        params=params_for(day),
        rows=rows,
        raw_file=raw_file,
    )


# --- typed projection ------------------------------------------------------


def test_identity_fields_stay_text_verbatim(conn) -> None:
    _load(conn, [ROW_KTB_3Y])
    row = conn.execute(
        "SELECT bas_dd, isu_cd, isu_nm, gov_bond_type FROM krx_bond_daily"
    ).fetchone()
    assert row["bas_dd"] == "20260731"
    assert row["isu_cd"] == "KR103502GA38"
    assert row["isu_nm"] == "국고03250-2910(24-5)"
    assert row["gov_bond_type"] == "국고채권"


def test_close_price_and_yield_are_real_with_commas_stripped(conn) -> None:
    """The one sanctioned interpretation: '10,077.80' -> 10077.80 REAL."""
    _load(conn, [ROW_KTB_3Y, ROW_KTB_10Y])
    rows = {
        row["isu_cd"]: row
        for row in conn.execute(
            "SELECT isu_cd, typeof(close_price) AS tp, typeof(close_yield) AS ty,"
            " close_price, close_yield FROM krx_bond_daily"
        )
    }
    assert rows["KR103502GA38"]["tp"] == "real"
    assert rows["KR103502GA38"]["ty"] == "real"
    assert rows["KR103502GA38"]["close_price"] == 10077.80
    assert rows["KR103502GA38"]["close_yield"] == 3.147
    assert rows["KR103502G9C1"]["close_price"] == 10551.12
    assert rows["KR103502G9C1"]["close_yield"] == 3.412


def test_empty_price_is_null_never_zero(conn) -> None:
    """An issue with no trades sends '' - stored as NULL."""
    _load(conn, [ROW_NO_TRADE])
    row = conn.execute(
        "SELECT close_price, close_yield FROM krx_bond_daily"
    ).fetchone()
    assert row["close_price"] is None
    assert row["close_yield"] is None


def test_all_returned_rows_are_stored(conn) -> None:
    _load(conn, [ROW_KTB_3Y, ROW_KTB_10Y, ROW_NO_TRADE])
    codes = {
        row["isu_cd"] for row in conn.execute("SELECT isu_cd FROM krx_bond_daily")
    }
    assert codes == {"KR103502GA38", "KR103502G9C1", "KR103501G4A7"}


# --- fetch bookkeeping -----------------------------------------------------


def test_non_trading_day_records_a_fetch_with_no_rows(conn) -> None:
    fetch_id, written = _load(conn, [])
    assert written == 0
    row = conn.execute("SELECT row_count FROM fetch WHERE id = ?", (fetch_id,)).fetchone()
    assert row["row_count"] == 0
    assert conn.execute("SELECT COUNT(*) FROM krx_bond_daily").fetchone()[0] == 0


def test_reload_is_idempotent(conn) -> None:
    """Loading the same day twice leaves one fetch row and one row per issue."""
    first_id, _ = _load(conn, [ROW_KTB_3Y, ROW_KTB_10Y])
    second_id, _ = _load(conn, [ROW_KTB_3Y, ROW_KTB_10Y])
    assert first_id == second_id
    assert conn.execute("SELECT COUNT(*) FROM fetch").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM krx_bond_daily").fetchone()[0] == 2


def test_reload_refreshes_values(conn) -> None:
    """A corrected response overwrites the stored one - the raw file is the archive."""
    _load(conn, [ROW_KTB_3Y])
    _load(conn, [{**ROW_KTB_3Y, "CLSPRC_YD": "3.150"}])
    row = conn.execute("SELECT close_yield FROM krx_bond_daily").fetchone()
    assert row["close_yield"] == 3.150


def test_bond_and_index_share_a_date_without_collision(conn) -> None:
    """The bond table is disjoint from krx_index_daily on the same bas_dd."""
    _load(conn, [ROW_KTB_3Y])
    load_index_day(
        conn,
        index="KOSPI",
        bas_dd=DAY,
        endpoint=INDEX_ENDPOINTS["KOSPI"],
        params=params_for(DAY),
        rows=[
            {
                "BAS_DD": "20260731",
                "IDX_CLSS": "KOSPI",
                "IDX_NM": "코스피",
                "CLSPRC_IDX": "6595.45",
                "FLUC_RT": "17.91",
            }
        ],
    )
    assert conn.execute("SELECT COUNT(*) FROM fetch").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM krx_bond_daily").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM krx_index_daily").fetchone()[0] == 1


# --- verification ----------------------------------------------------------


def test_verify_passes_right_after_load(conn) -> None:
    rows = [ROW_KTB_3Y, ROW_KTB_10Y, ROW_NO_TRADE]
    _load(conn, rows)
    assert verify_bond_day(conn, DAY, rows) == []


def test_verify_passes_on_a_non_trading_day(conn) -> None:
    _load(conn, [])
    assert verify_bond_day(conn, DAY, []) == []


def test_verify_flags_a_row_missing_from_db(conn) -> None:
    _load(conn, [ROW_KTB_3Y])
    problems = verify_bond_day(conn, DAY, [ROW_KTB_3Y, ROW_KTB_10Y])
    assert len(problems) == 1
    assert "KR103502G9C1" in problems[0]


def test_verify_flags_a_tampered_value(conn) -> None:
    _load(conn, [ROW_KTB_3Y])
    conn.execute(
        "UPDATE krx_bond_daily SET close_yield = 1.0 WHERE isu_cd = 'KR103502GA38'"
    )
    problems = verify_bond_day(conn, DAY, [ROW_KTB_3Y])
    assert len(problems) == 1
    assert "CLSPRC_YD" in problems[0]


# --- raw files -------------------------------------------------------------


def test_raw_path_uses_the_bond_kts_prefix(tmp_path: Path) -> None:
    path = raw_path(tmp_path, DAY)
    assert path.name == "BOND_KTS_20260731.json.gz"


def test_raw_file_round_trips_through_the_shared_gzip_format(tmp_path: Path) -> None:
    body = _body([ROW_KTB_3Y])
    path = raw_path(tmp_path, DAY)
    raw.write(path, body)
    assert raw.read_bytes(path) == body
    assert raw.read_rows(path) == [ROW_KTB_3Y]


def test_reload_from_raw_file_reproduces_the_database(conn, tmp_path: Path) -> None:
    """The raw file is a sufficient archive: the table is rebuildable from it."""
    path = raw_path(tmp_path, DAY)
    raw.write(path, _body([ROW_NO_TRADE, ROW_KTB_3Y]))
    _load(conn, raw.read_rows(path), raw_file=path)
    stored = conn.execute(
        "SELECT isu_cd, close_price FROM krx_bond_daily ORDER BY isu_cd"
    ).fetchall()
    assert [(row["isu_cd"], row["close_price"]) for row in stored] == [
        ("KR103501G4A7", None),
        ("KR103502GA38", 10077.80),
    ]


# --- client ----------------------------------------------------------------


def test_bond_fields_match_the_live_response_vocabulary() -> None:
    assert BOND_FIELDS == tuple(ROW_KTB_3Y.keys())


def test_fetch_bond_sends_auth_header_and_basdd() -> None:
    seen: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("AUTH_KEY")
        seen["path"] = request.url.path
        seen["basDd"] = request.url.params.get("basDd")
        return httpx.Response(200, content=_body([ROW_KTB_3Y]))

    with KrxClient("key", transport=httpx.MockTransport(handler)) as client:
        response = client.fetch_bond(DAY)

    assert seen["auth"] == "key"
    path = seen["path"]
    assert path is not None
    assert path.endswith("bon/kts_bydd_trd")
    assert seen["basDd"] == "20260731"
    assert response.rows == [ROW_KTB_3Y]
    assert response.body == _body([ROW_KTB_3Y])


def test_fetch_bond_401_raises_auth_error_without_retrying() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, json={"respMsg": "Unauthorized API Call"})

    with KrxClient("bad", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(KrxAuthError):
            client.fetch_bond(DAY)
    assert calls == 1


def test_fetch_bond_retries_5xx_then_succeeds() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls < 2:
            return httpx.Response(503)
        return httpx.Response(200, content=_body([ROW_KTB_3Y]))

    with KrxClient("key", max_attempts=3, transport=httpx.MockTransport(handler)) as client:
        assert client.fetch_bond(DAY).rows == [ROW_KTB_3Y]
    assert calls == 2


def test_fetch_bond_non_trading_day_is_empty_not_an_error() -> None:
    handler = httpx.MockTransport(lambda request: httpx.Response(200, content=_body([])))
    with KrxClient("key", transport=handler) as client:
        assert client.fetch_bond(DAY).rows == []


def test_parse_rows_rejects_garbage_for_bond_too() -> None:
    with pytest.raises(KrxError, match="not JSON"):
        parse_rows(b"<html>nope</html>")


# --- schema ----------------------------------------------------------------


def test_bond_table_exists_alongside_quotes_and_indices(conn) -> None:
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {"fetch", "krx_daily_quote", "krx_index_daily", "krx_bond_daily"} <= tables


def test_bond_columns_are_exactly_the_projection(conn) -> None:
    columns = [row[1] for row in conn.execute("PRAGMA table_info(krx_bond_daily)")]
    assert columns == ["fetch_id", *COLUMNS]
    assert COLUMNS == (
        "bas_dd",
        "isu_cd",
        "isu_nm",
        "gov_bond_type",
        "close_price",
        "close_yield",
    )


def test_bond_fetch_references_the_ledger(conn) -> None:
    fetch_id, _ = _load(conn, [ROW_KTB_3Y])
    row = conn.execute(
        "SELECT fetch_id, endpoint FROM krx_bond_daily JOIN fetch ON fetch.id = fetch_id"
    ).fetchone()
    assert row["fetch_id"] == fetch_id
    assert row["endpoint"] == "bon/kts_bydd_trd"
