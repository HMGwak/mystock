"""DART dividend (alotMatter.json) collection: parse, load, resume, CLI."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from mystock import cli
from mystock.l1a.dart import raw as dart_raw
from mystock.l1a.dart.client import (
    DIVIDEND_FIELDS,
    DartClient,
    DartQuotaExhausted,
    Row,
    parse_envelope,
)
from mystock.l1a.dart.dividends import (
    DividendCollectionResult,
    collect_dividends,
    dividend_settled,
)
from mystock.l1a.dart.load import load_dividends
from mystock.manage.connection import open_layer1a

CORP_A = "00126380"  # has dividend data
CORP_B = "00100258"  # 013 no data

DIVIDEND_ROWS: list[Row] = [
    {
        "rcept_no": "20250331002820",
        "corp_cls": "Y",
        "corp_code": CORP_A,
        "corp_name": "삼성전자",
        "se": "주당 현금배당금(원)",
        "stock_knd": "보통주",
        "thstrm": "1,446",
        "frmtrm": "361",
        "lwfr": "363",
        "stlm_dt": "2024-12-31",
    },
    {
        "rcept_no": "20250331002820",
        "corp_cls": "Y",
        "corp_code": CORP_A,
        "corp_name": "삼성전자",
        "se": "주당 현금배당금(원)",
        "stock_knd": "우선주",
        "thstrm": "1,447",
        "frmtrm": "362",
        "lwfr": "364",
        "stlm_dt": "2024-12-31",
    },
    {
        "rcept_no": "20250331002820",
        "corp_cls": "Y",
        "corp_code": CORP_A,
        "corp_name": "삼성전자",
        "se": "현금배당수익률(%)",
        "stock_knd": "보통주",
        "thstrm": "2.7",
        "frmtrm": "-",
        "lwfr": "-",
        "stlm_dt": "2024-12-31",
    },
]


def _envelope(status: str, rows: list[Row] | None = None) -> bytes:
    message = "정상" if status == "000" else "조회된 데이타가 없습니다."
    payload: dict[str, object] = {"status": status, "message": message}
    if rows is not None:
        payload["list"] = rows
    return json.dumps(payload, ensure_ascii=False).encode()


def _list_client(handler) -> DartClient:
    return DartClient("key", transport=httpx.MockTransport(handler))


@pytest.fixture
def conn(tmp_path: Path):
    connection = open_layer1a(tmp_path / "db" / "layer1a.db")
    connection.execute(
        "INSERT INTO fetch (id, source, endpoint, params_json, fetched_at, row_count)"
        " VALUES (0, 'dart', 'bootstrap', '{}', '2026-01-01T00:00:00Z', 0)"
    )
    for corp_code in (CORP_A, CORP_B):
        connection.execute(
            "INSERT INTO dart_corp (fetch_id, corp_code, corp_name, corp_eng_name, stock_code,"
            " modify_date) VALUES (0, ?, 'x', 'x', '000000', '20260101')",
            (corp_code,),
        )
    connection.commit()
    yield connection
    connection.close()


# --- client: parse the alotMatter envelope ----------------------------------


def test_fetch_dividends_parses_rows_verbatim() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["corp_code"] == CORP_A
        assert request.url.params["bsns_year"] == "2024"
        assert request.url.params["reprt_code"] == "11011"
        return httpx.Response(200, content=_envelope("000", DIVIDEND_ROWS))

    with _list_client(handler) as client:
        envelope = client.fetch_dividends(CORP_A, "2024")
    assert envelope.endpoint == "alotMatter.json"
    assert envelope.api_status == "000"
    assert len(envelope.rows) == 3
    assert envelope.rows[0]["thstrm"] == "1,446"  # comma format kept verbatim
    assert envelope.rows[2]["frmtrm"] == "-"  # '-' sentinel kept verbatim


def test_fetch_dividends_no_data_013_is_empty_not_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_envelope("013"))

    with _list_client(handler) as client:
        envelope = client.fetch_dividends(CORP_B, "2024")
    assert envelope.api_status == "013"
    assert envelope.rows == []


def test_fetch_dividends_quota_020_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_envelope("020"))

    with _list_client(handler) as client, pytest.raises(DartQuotaExhausted):
        client.fetch_dividends(CORP_A, "2024")


# --- load: fetch ledger + upsert rows ----------------------------------------


def test_load_dividends_records_fetch_and_rows_verbatim(conn) -> None:
    fetch_id, written = load_dividends(
        conn,
        corp_code=CORP_A,
        bsns_year="2024",
        reprt_code="11011",
        rows=parse_envelope(_envelope("000", DIVIDEND_ROWS), DIVIDEND_FIELDS)[2],
        api_status="000",
        api_message="정상",
        raw_file="l1_raw/dart/dividends/00126380/2024_20250331002820.json.gz",
    )
    assert fetch_id > 0
    assert written == 3
    fetch = conn.execute(
        "SELECT endpoint, params_json, api_status, row_count, raw_file FROM fetch"
        " WHERE id = ?",
        (fetch_id,),
    ).fetchone()
    assert fetch["endpoint"] == "alotMatter.json"
    assert json.loads(fetch["params_json"]) == {
        "corp_code": CORP_A,
        "bsns_year": "2024",
        "reprt_code": "11011",
    }
    rows = conn.execute(
        "SELECT corp_code, bsns_year, reprt_code, se, stock_knd, thstrm, frmtrm, stlm_dt"
        " FROM dart_dividend ORDER BY se, stock_knd"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        (CORP_A, "2024", "11011", "주당 현금배당금(원)", "보통주", "1,446", "361", "2024-12-31"),
        (CORP_A, "2024", "11011", "주당 현금배당금(원)", "우선주", "1,447", "362", "2024-12-31"),
        (CORP_A, "2024", "11011", "현금배당수익률(%)", "보통주", "2.7", "-", "2024-12-31"),
    ]


def test_load_dividends_records_empty_013_as_settled(conn) -> None:
    """A 013 no-data call still gets its fetch ledger row, and that is what
    makes the combo settled for reruns - mirror of the backfill's 013 handling."""
    fetch_id, written = load_dividends(
        conn,
        corp_code=CORP_B,
        bsns_year="2024",
        reprt_code="11011",
        rows=[],
        api_status="013",
        api_message="조회된 데이타가 없습니다.",
    )
    assert written == 0
    fetch = conn.execute(
        "SELECT api_status, row_count FROM fetch WHERE id = ?", (fetch_id,)
    ).fetchone()
    assert tuple(fetch) == ("013", 0)
    assert conn.execute("SELECT COUNT(*) FROM dart_dividend").fetchone()[0] == 0
    assert dividend_settled(conn, CORP_B, "2024", "11011")


def test_reloading_the_same_raw_file_is_a_no_op(conn) -> None:
    raw_file = "l1_raw/dart/dividends/00126380/2024_20250331002820.json.gz"
    kwargs = {
        "corp_code": CORP_A,
        "bsns_year": "2024",
        "reprt_code": "11011",
        "rows": parse_envelope(_envelope("000", DIVIDEND_ROWS), DIVIDEND_FIELDS)[2],
        "api_status": "000",
        "api_message": "정상",
        "raw_file": raw_file,
    }
    first_id, first_written = load_dividends(conn, **kwargs)
    second_id, second_written = load_dividends(conn, **kwargs)
    assert first_written == 3
    assert (second_id, second_written) == (first_id, 0)
    assert conn.execute("SELECT COUNT(*) FROM dart_dividend").fetchone()[0] == 3


def test_load_dividends_upserts_values_on_refetch(conn) -> None:
    """A corrected payload for the same (corp, year, reprt, se, stock_knd)
    refreshes values in place - one row per natural key, one fetch ledger row."""
    kwargs = {
        "corp_code": CORP_A,
        "bsns_year": "2024",
        "reprt_code": "11011",
        "api_status": "000",
        "api_message": "정상",
        "resume_existing_raw": False,
    }
    load_dividends(conn, rows=parse_envelope(_envelope("000", DIVIDEND_ROWS), DIVIDEND_FIELDS)[2],
                   raw_file="l1_raw/dart/dividends/00126380/2024_a.json.gz", **kwargs)
    corrected = [dict(row, thstrm="1,500") if row["se"] == "주당 현금배당금(원)"
                 and row["stock_knd"] == "보통주" else row for row in DIVIDEND_ROWS]
    load_dividends(conn, rows=parse_envelope(_envelope("000", corrected), DIVIDEND_FIELDS)[2],
                   raw_file="l1_raw/dart/dividends/00126380/2024_b.json.gz", **kwargs)
    rows = conn.execute("SELECT thstrm FROM dart_dividend WHERE se = '주당 현금배당금(원)'"
                        " AND stock_knd = '보통주'").fetchall()
    assert [tuple(r) for r in rows] == [("1,500",)]
    assert conn.execute("SELECT COUNT(*) FROM dart_dividend").fetchone()[0] == 3
    fetches = conn.execute(
        "SELECT COUNT(*) FROM fetch WHERE endpoint = 'alotMatter.json'"
    ).fetchone()[0]
    assert fetches == 1  # params-unique ledger row, values refreshed


# --- collector: listed universe x one year, resumable -------------------------


def test_collect_dividends_writes_raw_files_and_rows(conn, tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["corp_code"] == CORP_A:
            return httpx.Response(200, content=_envelope("000", DIVIDEND_ROWS))
        return httpx.Response(200, content=_envelope("013"))

    with _list_client(handler) as client:
        result = collect_dividends(
            conn, client, tmp_path / "raw", tmp_path, bsns_year="2024"
        )
    assert result.combos_checked == 2
    assert result.calls_made == 2
    assert result.corps_with_data == 1
    assert result.rows_loaded == 3
    assert not result.quota_exhausted

    data_path = tmp_path / "raw" / "dividends" / CORP_A / "2024_20250331002820.json.gz"
    empty_path = tmp_path / "raw" / "dividends" / CORP_B / "2024.json.gz"
    assert data_path.exists() and empty_path.exists()
    assert parse_envelope(dart_raw.read_gzip(data_path), DIVIDEND_FIELDS)[2][0]["thstrm"] == "1,446"
    assert conn.execute("SELECT COUNT(*) FROM dart_dividend").fetchone()[0] == 3


def test_collect_dividends_rerun_skips_settled_without_calls(conn, tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_envelope("013"))

    with _list_client(handler) as client:
        collect_dividends(conn, client, tmp_path / "raw", tmp_path, bsns_year="2024")

    def fail_handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("should not be called - both corps already settled")

    with _list_client(fail_handler) as client:
        result = collect_dividends(
            conn, client, tmp_path / "raw", tmp_path, bsns_year="2024"
        )
    assert result.calls_made == 0
    assert result.combos_skipped_settled == 2


def test_collect_dividends_max_calls_stops(conn, tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_envelope("013"))

    with _list_client(handler) as client:
        result = collect_dividends(
            conn, client, tmp_path / "raw", tmp_path, bsns_year="2024", max_calls=1
        )
    assert result.calls_made == 1
    assert result.combos_skipped_settled == 0


def test_collect_dividends_quota_exhausted_stops(conn, tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_envelope("020"))

    with _list_client(handler) as client:
        result = collect_dividends(
            conn, client, tmp_path / "raw", tmp_path, bsns_year="2024"
        )
    assert result.calls_made == 0
    assert result.quota_exhausted


# --- CLI + reload --------------------------------------------------------------


def _settings(tmp_path: Path, *, key2: str | None = "second") -> SimpleNamespace:
    return SimpleNamespace(
        layer1a_db=tmp_path / "db" / "layer1a.db",
        layer1b_db=tmp_path / "db" / "layer1b.db",
        dart_raw_dir=tmp_path / "raw",
        data_root=tmp_path,
        dart_api_key=SimpleNamespace(get_secret_value=lambda: "first"),
        dart_api_key_2=(
            SimpleNamespace(get_secret_value=lambda: key2) if key2 is not None else None
        ),
    )


def test_dividends_cli_falls_back_to_second_key_on_quota(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(cli, "Settings", lambda: _settings(tmp_path))
    attempts: list[int] = []

    def fake_collect(
        conn, client, raw_dir, data_root, *, bsns_year, max_calls=None, progress=print
    ):
        attempts.append(len(attempts))
        if len(attempts) == 1:
            return DividendCollectionResult(combos_checked=10, calls_made=2, quota_exhausted=True)
        return DividendCollectionResult(combos_checked=10, combos_skipped_settled=2, calls_made=1,
                                        corps_with_data=1, rows_loaded=5)

    monkeypatch.setattr(cli, "collect_dividends", fake_collect)
    monkeypatch.setattr(cli, "DartClient", lambda key: DartClient(key))
    monkeypatch.setattr(cli, "derive_dividend", lambda *a, **kw: 0)
    assert cli.main(["dart", "dividends", "--year", "2024", "--max-calls", "3"]) == 0
    assert attempts == [0, 1]  # first key quota-exhausted, second finished


def test_dividends_cli_requires_api_key(tmp_path: Path, monkeypatch) -> None:
    settings = _settings(tmp_path)
    settings.dart_api_key = None
    settings.dart_api_key_2 = None
    monkeypatch.setattr(cli, "Settings", lambda: settings)
    assert cli.main(["dart", "dividends", "--year", "2024"]) == 2


def test_reload_reconstructs_dividend_rows_from_preserved_raw(tmp_path: Path, monkeypatch) -> None:
    raw_dir = tmp_path / "raw"
    path = dart_raw.dividends_path(raw_dir, CORP_A, "2024", "20250331002820")
    dart_raw.write_gzip(path, _envelope("000", DIVIDEND_ROWS))
    monkeypatch.setattr(cli, "Settings", lambda: _settings(tmp_path))

    assert cli._cmd_dart_reload(argparse.Namespace()) == 0
    conn = open_layer1a(tmp_path / "db" / "layer1a.db")
    try:
        rows = conn.execute(
            "SELECT corp_code, bsns_year, se, stock_knd, thstrm FROM dart_dividend"
            " ORDER BY se, stock_knd"
        ).fetchall()
        assert len(rows) == 3
        assert tuple(rows[0]) == (CORP_A, "2024", "주당 현금배당금(원)", "보통주", "1,446")
    finally:
        conn.close()
