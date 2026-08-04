"""DART financials backfill: resume logic and the CFS->OFS fallback."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from mystock.l1a.dart.backfill import (
    attempted_fs_divs,
    backfill_year,
    has_report,
    listed_corp_codes,
    refetch_stale,
)
from mystock.l1a.dart.client import DartClient, Row
from mystock.l1a.dart.reconcile import FinancialFreshnessFinding
from mystock.manage.connection import open_layer1a

CORP_A = "00100258"  # never has data, both CFS/OFS always 013
CORP_B = "00101257"  # OFS has real data


def _envelope(status: str, rows: list[Row] | None = None) -> bytes:
    import json

    message = "정상" if status == "000" else "조회된 데이타가 없습니다."
    payload: dict[str, object] = {"status": status, "message": message}
    if rows is not None:
        payload["list"] = rows
    return json.dumps(payload, ensure_ascii=False).encode()


def _account_row(corp_code: str) -> Row:
    return {
        "rcept_no": "20260515000001",
        "reprt_code": "11012",
        "bsns_year": "2025",
        "corp_code": corp_code,
        "sj_div": "BS",
        "account_id": "ifrs-full_Assets",
        "account_nm": "자산총계",
        "account_detail": "-",
        "thstrm_amount": "1000",
        "ord": "1",
        "currency": "KRW",
    }


@pytest.fixture
def conn(tmp_path: Path):
    connection = open_layer1a(tmp_path / "db" / "layer1a.db")
    connection.execute(
        "INSERT INTO fetch (id, source, endpoint, params_json, fetched_at, row_count)"
        " VALUES (0, 'dart', 'bootstrap', '{}', '2026-01-01T00:00:00Z', 0)"
    )
    connection.execute(
        "INSERT INTO dart_account (account_id, account_nm, account_detail)"
        " VALUES ('ifrs-full_Assets', '자산총계', '')"
    )
    connection.execute(
        "INSERT INTO dart_corp (fetch_id, corp_code, corp_name, corp_eng_name, stock_code,"
        " modify_date) VALUES (0, ?, 'x', 'x', '000000', '20260101')",
        (CORP_A,),
    )
    connection.commit()
    yield connection
    connection.close()


def test_listed_corp_codes_filters_unlisted(conn) -> None:
    conn.execute(
        "INSERT INTO dart_corp (fetch_id, corp_code, corp_name, corp_eng_name, stock_code,"
        " modify_date) VALUES (0, '00999999', 'unlisted', 'x', ' ', '20260101')"
    )
    codes = listed_corp_codes(conn)
    assert codes == [CORP_A]  # the ' '-sentinel unlisted company is excluded


def test_cfs_and_ofs_both_no_data_in_one_run(conn, tmp_path: Path) -> None:
    """Both sides come back empty in the SAME run - the bug this regresses."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.params["fs_div"])
        return httpx.Response(200, content=_envelope("013"))

    with DartClient("key", transport=httpx.MockTransport(handler)) as client:
        result = backfill_year(
            conn,
            client,
            tmp_path / "raw",
            tmp_path,
            bsns_year="2025",
            report_codes=("11012",),
        )
    assert calls == ["CFS", "OFS"]  # both tried in this one call to backfill_year
    assert result.calls_made == 2
    assert result.reports_filled == 0
    assert not has_report(conn, CORP_A, "2025", "11012")


def test_cfs_no_data_then_ofs_has_data_same_run(conn, tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        fs_div = request.url.params["fs_div"]
        if fs_div == "CFS":
            return httpx.Response(200, content=_envelope("013"))
        return httpx.Response(200, content=_envelope("000", [_account_row(CORP_A)]))

    with DartClient("key", transport=httpx.MockTransport(handler)) as client:
        result = backfill_year(
            conn,
            client,
            tmp_path / "raw",
            tmp_path,
            bsns_year="2025",
            report_codes=("11012",),
        )
    assert result.calls_made == 2  # CFS then OFS, both in this run
    assert result.reports_filled == 1
    assert has_report(conn, CORP_A, "2025", "11012")


def test_cfs_has_data_never_tries_ofs(conn, tmp_path: Path) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.params["fs_div"])
        return httpx.Response(200, content=_envelope("000", [_account_row(CORP_A)]))

    with DartClient("key", transport=httpx.MockTransport(handler)) as client:
        backfill_year(
            conn,
            client,
            tmp_path / "raw",
            tmp_path,
            bsns_year="2025",
            report_codes=("11012",),
        )
    assert calls == ["CFS"]  # never mixes CFS+OFS for one report


def test_already_have_data_skips_without_any_call(conn, tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("should not be called - report already has data")

    conn.execute(
        "INSERT INTO dart_financial_row (fetch_id, response_pos, fs_div, corp_code,"
        " bsns_year, reprt_code, account_pk)"
        " VALUES (0, 0, 'CFS', ?, '2025', '11012',"
        " (SELECT account_pk FROM dart_account LIMIT 1))",
        (CORP_A,),
    )
    conn.commit()
    with DartClient("key", transport=httpx.MockTransport(handler)) as client:
        result = backfill_year(
            conn,
            client,
            tmp_path / "raw",
            tmp_path,
            bsns_year="2025",
            report_codes=("11012",),
        )
    assert result.calls_made == 0
    assert result.combos_skipped_have_data == 1


def test_resume_across_runs_only_tries_what_is_left(conn, tmp_path: Path) -> None:
    """An interrupted run (CFS already tried, OFS not) resumes with OFS only."""
    conn.execute(
        "INSERT INTO fetch (source, endpoint, params_json, fetched_at, api_status, row_count)"
        " VALUES ('dart', 'fnlttSinglAcntAll.json',"
        ' \'{"corp_code":"' + CORP_A + '","bsns_year":"2025","reprt_code":"11012",'
        '"fs_div":"CFS"}\', "2026-01-01T00:00:00Z", "013", 0)'
    )
    conn.commit()
    assert attempted_fs_divs(conn, CORP_A, "2025", "11012") == {"CFS"}

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.params["fs_div"])
        return httpx.Response(200, content=_envelope("013"))

    with DartClient("key", transport=httpx.MockTransport(handler)) as client:
        backfill_year(
            conn,
            client,
            tmp_path / "raw",
            tmp_path,
            bsns_year="2025",
            report_codes=("11012",),
        )
    assert calls == ["OFS"]  # CFS not re-tried


def test_refetch_stale_bypasses_has_report_and_attempted_fs_divs(conn, tmp_path: Path) -> None:
    """A combo backfill_year would skip forever must still get refetched."""
    conn.execute(
        "INSERT INTO dart_financial_row (fetch_id, response_pos, fs_div, corp_code,"
        " bsns_year, reprt_code, rcept_no, account_pk)"
        " VALUES (0, 0, 'CFS', ?, '2025', '11012', 'old',"
        " (SELECT account_pk FROM dart_account LIMIT 1))",
        (CORP_A,),
    )
    conn.execute(
        "INSERT INTO fetch (source, endpoint, params_json, fetched_at, api_status, row_count)"
        " VALUES ('dart', 'fnlttSinglAcntAll.json',"
        ' \'{"corp_code":"' + CORP_A + '","bsns_year":"2025","reprt_code":"11012",'
        '"fs_div":"CFS"}\', "2026-01-01T00:00:00Z", "000", 1)'
    )
    conn.commit()
    assert has_report(conn, CORP_A, "2025", "11012")
    assert attempted_fs_divs(conn, CORP_A, "2025", "11012") == {"CFS"}

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.params["fs_div"])
        return httpx.Response(200, content=_envelope("000", [_account_row(CORP_A)]))

    stale = (
        FinancialFreshnessFinding(
            corp_code=CORP_A,
            bsns_year="2025",
            reprt_code="11012",
            fs_div="CFS",
            fetch_id=1,
            reason_code="EMPTY_SUCCESS_PAYLOAD",
        ),
    )
    with DartClient("key", transport=httpx.MockTransport(handler)) as client:
        result = refetch_stale(conn, client, tmp_path / "raw", tmp_path, stale=stale)
    assert calls == ["CFS"]  # made the call despite has_report/attempted_fs_divs saying no
    assert result.calls_made == 1
    assert result.reports_filled == 1


def test_refetch_stale_uses_the_finding_fs_div_only(conn, tmp_path: Path) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.params["fs_div"])
        return httpx.Response(200, content=_envelope("000", [_account_row(CORP_A)]))

    stale = (
        FinancialFreshnessFinding(
            corp_code=CORP_A,
            bsns_year="2025",
            reprt_code="11012",
            fs_div="OFS",
            fetch_id=1,
            reason_code="EMPTY_SUCCESS_PAYLOAD",
        ),
    )
    with DartClient("key", transport=httpx.MockTransport(handler)) as client:
        result = refetch_stale(conn, client, tmp_path / "raw", tmp_path, stale=stale)
    assert calls == ["OFS"]
    assert result.calls_made == 1
    assert result.reports_filled == 1


def test_max_calls_stops_mid_backfill(conn, tmp_path: Path) -> None:
    conn.execute(
        "INSERT INTO dart_corp (fetch_id, corp_code, corp_name, corp_eng_name, stock_code,"
        " modify_date) VALUES (0, '00100259', 'y', 'y', '000001', '20260101')"
    )
    conn.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_envelope("013"))

    with DartClient("key", transport=httpx.MockTransport(handler)) as client:
        result = backfill_year(
            conn,
            client,
            tmp_path / "raw",
            tmp_path,
            bsns_year="2025",
            report_codes=("11011", "11012"),
            max_calls=1,
        )
    assert result.calls_made == 1
