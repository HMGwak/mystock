from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import httpx

from mystock.db.ingestion.dart import raw as dart_raw
from mystock.db.ingestion.dart.client import DartClient, Row
from mystock.db.ingestion.dart.filings import collect_filings, three_month_windows
from mystock.db.ingestion.dart.load import load_corp_list, load_filing_page, load_financials
from mystock.db.ingestion.dart.reconcile import financial_freshness_audit, reconcile_year
from mystock.db.storage.connection import open_layer1a
from mystock.presentation import cli


def _list_body(rows: list[Row], *, total_page: int | str | None = None) -> bytes:
    payload: dict[str, object] = {"status": "000", "message": "정상", "list": rows}
    if total_page is not None:
        payload["total_page"] = total_page
    return json.dumps(payload, ensure_ascii=False).encode()


def _filing(
    receipt: str,
    corp: str = "00000001",
    name: str = "사업보고서(2025.12)",
    rcept_dt: str = "20260301",
) -> Row:
    return {
        "rcept_no": receipt,
        "corp_code": corp,
        "corp_name": "테스트",
        "stock_code": "000001",
        "corp_cls": "Y",
        "report_nm": name,
        "flr_nm": "테스트",
        "rcept_dt": rcept_dt,
        "rm": "",
    }


def test_three_month_windows_are_contiguous_and_inclusive() -> None:
    windows = three_month_windows(date(2025, 1, 15), date(2025, 8, 2))
    assert windows == [
        (date(2025, 1, 15), date(2025, 3, 31)),
        (date(2025, 4, 1), date(2025, 6, 30)),
        (date(2025, 7, 1), date(2025, 8, 2)),
    ]


def test_collection_paginates_empty_pages_and_preserves_refetches(tmp_path: Path) -> None:
    conn = open_layer1a(tmp_path / "db.sqlite")
    calls: list[int] = []
    payloads = {
        1: _list_body([_filing("r1")], total_page="2"),
        2: _list_body([_filing("r2")], total_page="2"),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page_no"])
        calls.append(page)
        return httpx.Response(200, content=payloads[page])

    try:
        with DartClient("key", transport=httpx.MockTransport(handler)) as client:
            first = collect_filings(
                conn,
                client,
                tmp_path / "raw",
                tmp_path,
                start=date(2025, 1, 1),
                end=date(2025, 1, 1),
            )
        with DartClient("key", transport=httpx.MockTransport(handler)) as client:
            second = collect_filings(
                conn,
                client,
                tmp_path / "raw",
                tmp_path,
                start=date(2025, 1, 1),
                end=date(2025, 1, 1),
            )
        assert calls == [1, 2, 1, 2]
        assert first.pages_loaded == second.pages_loaded == 2
        assert first.filings_inserted == 2
        assert second.filings_inserted == 0
        raw_files = sorted((tmp_path / "raw" / "filings").rglob("*.json.gz"))
        assert len(raw_files) == 4
        assert conn.execute("SELECT COUNT(*) FROM dart_filing").fetchone()[0] == 2
    finally:
        conn.close()


def test_collection_quota_stops_and_counts_consumed_call(tmp_path: Path) -> None:
    conn = open_layer1a(tmp_path / "db.sqlite")
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        status = "020" if calls == 2 else "000"
        body = (
            _list_body([_filing("r1")])
            if status == "000"
            else b'{"status":"020","message":"quota"}'
        )
        return httpx.Response(200, content=body)

    try:
        with DartClient("key", transport=httpx.MockTransport(handler)) as client:
            result = collect_filings(
                conn,
                client,
                tmp_path / "raw",
                tmp_path,
                start=date(2025, 1, 1),
                end=date(2025, 4, 1),
            )
        assert result.quota_exhausted is True
        assert result.calls_made == 2
        assert result.pages_loaded == 1
        assert conn.execute("SELECT COUNT(*) FROM dart_filing").fetchone()[0] == 1
    finally:
        conn.close()


def test_collection_empty_response_is_preserved_and_loaded(tmp_path: Path) -> None:
    conn = open_layer1a(tmp_path / "db.sqlite")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content='{"status":"013","message":"조회된 데이타가 없습니다."}'.encode(),
        )

    try:
        with DartClient("key", transport=httpx.MockTransport(handler)) as client:
            result = collect_filings(
                conn,
                client,
                tmp_path / "raw",
                tmp_path,
                start=date(2025, 1, 1),
                end=date(2025, 1, 1),
            )
        assert result.complete is True
        assert result.pages_loaded == result.calls_made == 1
        assert conn.execute("SELECT COUNT(*) FROM dart_filing").fetchone()[0] == 0
        assert tuple(
            conn.execute(
                "SELECT api_status, row_count FROM fetch WHERE endpoint='list.json'"
            ).fetchone()
        ) == ("013", 0)
        assert list((tmp_path / "raw" / "filings").rglob("*.json.gz"))
    finally:
        conn.close()


def test_quota_resume_starts_at_interrupted_page_without_rescan(tmp_path: Path) -> None:
    conn = open_layer1a(tmp_path / "db.sqlite")
    first_calls: list[int] = []

    def first_handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page_no"])
        first_calls.append(page)
        if page == 1:
            return httpx.Response(200, content=_list_body([_filing("r1")], total_page=2))
        return httpx.Response(200, content=b'{"status":"020","message":"quota"}')

    second_calls: list[int] = []

    def second_handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page_no"])
        second_calls.append(page)
        if page == 2:
            return httpx.Response(200, content=_list_body([_filing("r2")], total_page=2))
        return httpx.Response(200, content=b'{"status":"013","message":"empty"}')

    try:
        with DartClient("first", transport=httpx.MockTransport(first_handler)) as client:
            first = collect_filings(
                conn,
                client,
                tmp_path / "raw",
                tmp_path,
                start=date(2025, 1, 1),
                end=date(2025, 4, 1),
            )
        assert first_calls == [1, 2]
        assert first.next_window_index == 0
        assert first.next_page_no == 2
        with DartClient("second", transport=httpx.MockTransport(second_handler)) as client:
            second = collect_filings(
                conn,
                client,
                tmp_path / "raw",
                tmp_path,
                start=date(2025, 1, 1),
                end=date(2025, 4, 1),
                resume_from=(first.next_window_index, first.next_page_no),
            )
        assert second_calls == [2, 1]
        assert second.complete is True
        assert conn.execute("SELECT COUNT(*) FROM dart_filing").fetchone()[0] == 2
    finally:
        conn.close()


def test_filings_cli_switches_key_with_resume_cursor(tmp_path: Path, monkeypatch) -> None:
    settings = SimpleNamespace(
        layer1a_db=tmp_path / "db.sqlite",
        dart_raw_dir=tmp_path / "raw",
        data_root=tmp_path,
        dart_api_key=SimpleNamespace(get_secret_value=lambda: "first"),
        dart_api_key_2=SimpleNamespace(get_secret_value=lambda: "second"),
    )
    first_calls: list[int] = []

    def first_handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page_no"])
        first_calls.append(page)
        if page == 1:
            return httpx.Response(200, content=_list_body([_filing("cli-r1")], total_page=2))
        return httpx.Response(200, content=b'{"status":"020","message":"quota"}')

    second_calls: list[int] = []

    def second_handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page_no"])
        second_calls.append(page)
        if page == 2:
            return httpx.Response(200, content=_list_body([_filing("cli-r2")], total_page=2))
        return httpx.Response(200, content=b'{"status":"013","message":"empty"}')

    first = DartClient("first", transport=httpx.MockTransport(first_handler))
    second = DartClient("second", transport=httpx.MockTransport(second_handler))

    class ClientFactory:
        def __new__(cls, key: str):
            return first if key == "first" else second

    monkeypatch.setattr(cli, "Settings", lambda: settings)
    monkeypatch.setattr(cli, "DartClient", ClientFactory)
    try:
        exit_code = cli.main(["dart", "filings", "--from", "2025-01-01", "--to", "2025-04-01"])
        assert exit_code == 0
        assert first_calls == [1, 2]
        assert second_calls == [2, 1]
    finally:
        first.close()
        second.close()
    conn = open_layer1a(settings.layer1a_db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM dart_filing").fetchone()[0] == 2
    finally:
        conn.close()


def test_filings_update_starts_from_max_rcept_dt_watermark(tmp_path: Path, monkeypatch) -> None:
    settings = SimpleNamespace(
        layer1a_db=tmp_path / "db.sqlite",
        dart_raw_dir=tmp_path / "raw",
        data_root=tmp_path,
        dart_api_key=SimpleNamespace(get_secret_value=lambda: "only"),
        dart_api_key_2=None,
    )
    conn = open_layer1a(settings.layer1a_db)
    load_filing_page(
        conn,
        [_filing("existing", name="사업보고서(2025.12)")],
        bgn_de="20260301",
        end_de="20260301",
        page_no=1,
        page_count=100,
        corp_code=None,
        last_reprt_at=None,
        api_status="000",
        api_message="정상",
    )
    conn.close()
    monkeypatch.setattr(cli, "Settings", lambda: settings)

    requested_bgn_de: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_bgn_de.append(request.url.params["bgn_de"])
        return httpx.Response(200, content=_list_body([]))

    monkeypatch.setattr(
        cli, "DartClient", lambda key: DartClient(key, transport=httpx.MockTransport(handler))
    )
    exit_code = cli.main(["dart", "filings-update"])
    assert exit_code == 0
    # existing row's rcept_dt (20260301) is the watermark, re-touched inclusive
    assert requested_bgn_de and requested_bgn_de[0] == "20260301"


def test_filings_update_errors_on_empty_dart_filing(tmp_path: Path, monkeypatch) -> None:
    settings = SimpleNamespace(
        layer1a_db=tmp_path / "db.sqlite",
        dart_raw_dir=tmp_path / "raw",
        data_root=tmp_path,
        dart_api_key=SimpleNamespace(get_secret_value=lambda: "only"),
        dart_api_key_2=None,
    )
    open_layer1a(settings.layer1a_db).close()
    monkeypatch.setattr(cli, "Settings", lambda: settings)
    assert cli.main(["dart", "filings-update"]) == 2


def test_reload_reconstructs_filing_rows_from_preserved_raw(tmp_path: Path, monkeypatch) -> None:
    raw_dir = tmp_path / "raw"
    data_root = tmp_path
    raw_path = dart_raw.filing_page_path(raw_dir, "20250101", "20250331", 1)
    dart_raw.write_gzip(raw_path, _list_body([_filing("reload-r1")]))
    settings = SimpleNamespace(
        layer1a_db=tmp_path / "db.sqlite", dart_raw_dir=raw_dir, data_root=data_root
    )
    monkeypatch.setattr(cli, "Settings", lambda: settings)

    assert cli._cmd_dart_reload(argparse.Namespace()) == 0
    conn = open_layer1a(settings.layer1a_db)
    try:
        row = conn.execute("SELECT rcept_no, report_nm FROM dart_filing").fetchone()
        assert tuple(row) == ("reload-r1", "사업보고서(2025.12)")
    finally:
        conn.close()


def test_reconcile_cli_strict_only_fails_on_finance_to_filing_gap(
    tmp_path: Path, monkeypatch
) -> None:
    settings = SimpleNamespace(
        layer1a_db=tmp_path / "db.sqlite", dart_raw_dir=tmp_path / "raw", data_root=tmp_path
    )
    conn = open_layer1a(settings.layer1a_db)
    load_financials(
        conn,
        corp_code="00000001",
        bsns_year="2025",
        reprt_code="11011",
        fs_div="OFS",
        rows=[
            {
                "rcept_no": "missing-cli",
                "corp_code": "00000001",
                "bsns_year": "2025",
                "reprt_code": "11011",
            }
        ],
        api_status="000",
        api_message="정상",
    )
    conn.close()
    monkeypatch.setattr(cli, "Settings", lambda: settings)

    normal = cli.build_parser().parse_args(["dart", "reconcile", "--year", "2025"])
    strict = cli.build_parser().parse_args(["dart", "reconcile", "--year", "2025", "--strict"])
    assert normal.func(normal) == 0
    assert strict.func(strict) == 1


def test_freshness_audit_ignores_later_nonfinancial_filing_correction(
    tmp_path: Path,
) -> None:
    conn = open_layer1a(tmp_path / "db.sqlite")
    try:
        load_filing_page(
            conn,
            [
                _filing("orig", name="사업보고서(2025.12)", rcept_dt="20260301"),
                _filing("corr", name="[기재정정] 사업보고서(2025.12)", rcept_dt="20260315"),
            ],
            bgn_de="20250101",
            end_de="20250331",
            page_no=1,
            page_count=100,
            corp_code=None,
            last_reprt_at=None,
            api_status="000",
            api_message="정상",
        )
        # A later filing correction does not affect a successful financial
        # payload whose own receipt is unchanged.
        load_financials(
            conn,
            corp_code="00000001",
            bsns_year="2025",
            reprt_code="11011",
            fs_div="OFS",
            rows=[
                {
                    "rcept_no": "orig",
                    "corp_code": "00000001",
                    "bsns_year": "2025",
                    "reprt_code": "11011",
                    "sj_div": "BS",
                }
            ],
            api_status="000",
            api_message="정상",
            http_status=200,
            raw_file="raw/orig.json.gz",
        )
        assert financial_freshness_audit(conn, "2025") == ()
    finally:
        conn.close()


def test_freshness_audit_ignores_combo_with_no_financial_payload_yet(tmp_path: Path) -> None:
    conn = open_layer1a(tmp_path / "db.sqlite")
    try:
        load_filing_page(
            conn,
            [_filing("orig", name="사업보고서(2025.12)")],
            bgn_de="20250101",
            end_de="20250331",
            page_no=1,
            page_count=100,
            corp_code=None,
            last_reprt_at=None,
            api_status="000",
            api_message="정상",
        )
        assert financial_freshness_audit(conn, "2025") == ()
    finally:
        conn.close()


def test_freshness_audit_accepts_a_proven_payload_even_with_later_filing(
    tmp_path: Path,
) -> None:
    conn = open_layer1a(tmp_path / "db.sqlite")
    try:
        load_filing_page(
            conn,
            [
                _filing("orig", name="사업보고서(2025.12)", rcept_dt="20260301"),
                _filing("corr", name="[기재정정] 사업보고서(2025.12)", rcept_dt="20260315"),
            ],
            bgn_de="20250101",
            end_de="20250331",
            page_no=1,
            page_count=100,
            corp_code=None,
            last_reprt_at=None,
            api_status="000",
            api_message="정상",
        )
        load_financials(
            conn,
            corp_code="00000001",
            bsns_year="2025",
            reprt_code="11011",
            fs_div="OFS",
            rows=[
                {
                    "rcept_no": "corr",
                    "corp_code": "00000001",
                    "bsns_year": "2025",
                    "reprt_code": "11011",
                    "sj_div": "BS",
                }
            ],
            api_status="000",
            api_message="정상",
            http_status=200,
            raw_file="raw/corr.json.gz",
        )
        assert financial_freshness_audit(conn, "2025") == ()
    finally:
        conn.close()


def test_reconcile_reports_both_directions_and_diagnostics(tmp_path: Path) -> None:
    conn = open_layer1a(tmp_path / "db.sqlite")
    try:
        load_corp_list(
            conn,
            [
                {
                    "corp_code": "00000001",
                    "corp_name": "listed",
                    "corp_eng_name": "x",
                    "stock_code": "000001",
                    "modify_date": "20260101",
                },
                {
                    "corp_code": "00000002",
                    "corp_name": "unlisted",
                    "corp_eng_name": "x",
                    "stock_code": " ",
                    "modify_date": "20260101",
                },
            ],
            as_of=date(2026, 1, 1),
        )
        load_filing_page(
            conn,
            [_filing("present")],
            bgn_de="20250101",
            end_de="20250331",
            page_no=1,
            page_count=100,
            corp_code=None,
            last_reprt_at=None,
            api_status="000",
            api_message="정상",
        )
        load_filing_page(
            conn,
            [
                _filing("missing", corp="00000001"),
                _filing("corr", corp="00000001", name="[기재정정] 사업보고서(2025.12)"),
                _filing("unlisted", corp="00000002"),
            ],
            bgn_de="20250101",
            end_de="20250331",
            page_no=2,
            page_count=100,
            corp_code=None,
            last_reprt_at=None,
            api_status="000",
            api_message="정상",
        )
        financial = {
            "rcept_no": "present",
            "reprt_code": "11011",
            "bsns_year": "2025",
            "corp_code": "00000001",
            "account_nm": "자산",
            "sj_div": "BS",
        }
        load_financials(
            conn,
            corp_code="00000001",
            bsns_year="2025",
            reprt_code="11011",
            fs_div="OFS",
            rows=[financial, {**financial, "account_nm": "부채"}],
            api_status="000",
            api_message="정상",
        )
        load_financials(
            conn,
            corp_code="00000001",
            bsns_year="2025",
            reprt_code="11011",
            fs_div="OFS",
            rows=[{**financial, "rcept_no": "orphan"}],
            api_status="000",
            api_message="정상",
        )
        result = reconcile_year(conn, "2025")
        assert result.financial_count == 2
        assert result.missing_count == 1
        assert result.missing_finance_rcept_nos == ("orphan",)
        assert [item.rcept_no for item in result.missing_regular_finance] == [
            "corr",
            "missing",
            "unlisted",
        ]
        correction = result.missing_regular_finance[0]
        assert correction.is_correction is True
        assert correction.listed_backfill_eligible is True
        assert correction.alternate_financial_rcept_no == "orphan"
        assert result.missing_regular_finance[-1].listed_backfill_eligible is False
        limited = reconcile_year(conn, "2025", sample_size=1)
        assert limited.missing_count == 1
        assert len(limited.missing_finance_sample) == 1
        assert len(limited.regular_missing_sample) == 1
    finally:
        conn.close()


def test_reconcile_uses_proven_six_month_fiscal_calendar_for_quarter(tmp_path: Path) -> None:
    conn = open_layer1a(tmp_path / "db.sqlite")
    try:
        load_filing_page(
            conn,
            [_filing("jun-quarter", name="분기보고서(2025.09)")],
            bgn_de="20250101",
            end_de="20250331",
            page_no=1,
            page_count=100,
            corp_code=None,
            last_reprt_at=None,
            api_status="000",
            api_message="정상",
        )

        # L1a alone has no proven calendar, so the ambiguous quarter is not
        # misclassified through the old March/September fixed rule.
        assert reconcile_year(conn, "2025").missing_regular_finance == ()

        result = reconcile_year(conn, "2025", fiscal_month_by_corp={"00000001": 6})
        assert [item.reprt_code for item in result.missing_regular_finance] == ["11013"]
    finally:
        conn.close()
