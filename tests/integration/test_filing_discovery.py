"""Unit tests for filing discovery + amendment tracking (plan todo 6).

All HTTP is mocked via httpx.MockTransport - no real API calls. list.json
fixtures are hand-built per the OpenDART spec (.omo/drafts/research/
opendart-api.md): envelope fields status/message/page_no/page_count/
total_count/total_page, rows with corp_cls/corp_name/corp_code/stock_code/
report_nm/rcept_no/flr_nm/rcept_dt/rm. Dates and the KST clock are injected,
so tests are fully deterministic.
"""

import gzip
import hashlib
import json
import sqlite3
from datetime import date
from pathlib import Path

import httpx
import pytest

from mystock.config import Settings
from mystock.db.ingestion.dart import (
    DartClient,
    FetchedPayload,
    RawFileStore,
    classify_periodic_report,
    discover_filings,
    latest_filing_revision_token,
    normalize_report_name,
    parse_filing_list,
    request_fingerprint,
)
from mystock.db.storage.database import connect
from mystock.db.storage.schema import apply_schema

API_KEY = "unit-test-dart-key-0123456789abcdef"  # fake; must never be persisted
FIXED_DAY = date(2026, 7, 30)
CORP = "00126380"  # 삼성전자-like seed corporation
CORP2 = "00164779"  # 하이닉스-like seed corporation


# ---------------------------------------------------------------- helpers


class Router:
    """MockTransport handler dispatching on URL path, recording every request."""

    def __init__(self) -> None:
        self._routes = {}
        self.requests: list[httpx.Request] = []

    def add(self, path, responder) -> "Router":
        self._routes[path] = responder
        return self

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        responder = self._routes.get(request.url.path)
        if responder is None:
            return httpx.Response(404, content=b"no mock route")
        return responder(request)


def make_client(router: Router) -> DartClient:
    return DartClient(API_KEY, transport=httpx.MockTransport(router), sleep=lambda _: None)


def make_settings(tmp_path: Path) -> Settings:
    return Settings(dart_api_key=API_KEY, data_root=tmp_path / "data")


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    connection = connect(tmp_path / "db" / "mystock.db")
    apply_schema(connection)
    yield connection
    connection.close()


def seed_corporation(conn: sqlite3.Connection, corp_code: str, corp_name: str) -> int:
    conn.execute(
        "INSERT INTO l1b_corporation (corp_code, corp_name, created_at) VALUES (?, ?, ?)",
        (corp_code, corp_name, "2026-07-30T00:00:00.000Z"),
    )
    conn.commit()
    return conn.execute(
        "SELECT id FROM l1b_corporation WHERE corp_code = ?", (corp_code,)
    ).fetchone()[0]


def filing_row(
    rcept_no: str,
    report_nm: str,
    rcept_dt: str,
    corp_code: str = CORP,
    corp_cls: str = "Y",
    stock_code: str = "005930",
) -> dict:
    return {
        "corp_cls": corp_cls,
        "corp_name": "테스트기업(주)",
        "corp_code": corp_code,
        "stock_code": stock_code,
        "report_nm": report_nm,
        "rcept_no": rcept_no,
        "flr_nm": "테스트",
        "rcept_dt": rcept_dt,
        "rm": "",
    }


def list_body(
    rows: list,
    *,
    page_no: int = 1,
    total_page: int = 1,
    status: str = "000",
) -> bytes:
    return json.dumps(
        {
            "status": status,
            "message": "정상" if status == "000" else "조회된 데이타가 없습니다.",
            "page_no": page_no,
            "page_count": 100,
            "total_count": len(rows),
            "total_page": total_page,
            "list": rows,
        },
        ensure_ascii=False,
    ).encode("utf-8")


def paged_router(pages: dict[int, bytes]) -> Router:
    def respond(request: httpx.Request) -> httpx.Response:
        page_no = int(request.url.params["page_no"])
        return httpx.Response(200, content=pages[page_no])

    return Router().add("/api/list.json", respond)


def static_router(body: bytes) -> Router:
    return Router().add("/api/list.json", lambda request: httpx.Response(200, content=body))


def run_discovery(conn, tmp_path: Path, router: Router, **kwargs):
    settings = make_settings(tmp_path)
    client = make_client(router)
    store = RawFileStore(conn)
    return discover_filings(conn, client, store, settings, today=FIXED_DAY, **kwargs)


def filing_by_receipt(conn: sqlite3.Connection, receipt_no: str):
    return conn.execute(
        "SELECT receipt_no, business_year, report_code, report_name, accepted_at,"
        " is_amendment, amends_receipt_no FROM l1b_filing WHERE receipt_no = ?",
        (receipt_no,),
    ).fetchone()


# ------------------------------------------------- normalization / classify units


def test_normalize_report_name_strips_prefixes_and_whitespace() -> None:
    assert normalize_report_name("사업보고서 (2024.12)") == ("사업보고서(2024.12)", False)
    assert normalize_report_name("[기재정정]사업보고서(2024.12)") == ("사업보고서(2024.12)", True)
    assert normalize_report_name("[첨부정정] 사업보고서 (2024.12)") == ("사업보고서(2024.12)", True)
    assert normalize_report_name("[첨부추가]반기보고서 (2025.06)") == ("반기보고서(2025.06)", True)
    ordered = normalize_report_name("[정정명령부과]사업보고서 (2024.12)")
    assert ordered == ("사업보고서(2024.12)", True)
    # stacked prefixes are stripped repeatedly
    stacked = "[첨부정정][기재정정]분기보고서 (2026.03)"
    assert normalize_report_name(stacked) == ("분기보고서(2026.03)", True)
    # a bracketed token that is not an amendment prefix is kept
    assert normalize_report_name("[기타]증권신고서") == ("[기타]증권신고서", False)


def test_classify_periodic_report() -> None:
    assert classify_periodic_report("사업보고서(2024.12)") == ("11011", "2024")
    assert classify_periodic_report("반기보고서(2025.06)") == ("11012", "2025")
    assert classify_periodic_report("분기보고서(2026.03)") == ("11013", "2026")
    assert classify_periodic_report("분기보고서(2026.09)") == ("11014", "2026")
    # other disclosure types and odd quarter months are not registrable
    assert classify_periodic_report("증권신고서(지분증권)") is None
    assert classify_periodic_report("분기보고서(2026.05)") is None
    assert classify_periodic_report("사업보고서") is None  # no period suffix


def test_parse_filing_list_counts_malformed_rows() -> None:
    body = list_body(
        [
            filing_row("20260331000001", "사업보고서 (2025.12)", "20260331"),
            {"corp_code": CORP, "rcept_dt": "20260331"},  # missing report_nm + rcept_no
            filing_row("20260331000002", "", "20260331"),  # blank report_nm
            "not-a-row",
        ]
    )
    entries, skipped, total_page = parse_filing_list(body)
    assert [entry.rcept_no for entry in entries] == ["20260331000001"]
    assert skipped == 3
    assert total_page == 1


# ------------------------------------------------------------- pagination


def test_multi_page_window_is_paginated_fully(conn, tmp_path: Path) -> None:
    seed_corporation(conn, CORP, "삼성전자(주)")
    page1_rows = [
        filing_row(f"2026050{i:09d}", "사업보고서 (2025.12)", f"202605{(i % 28) + 1:02d}")
        for i in range(100)
    ]
    page2_rows = [filing_row("20260601000099", "사업보고서 (2025.12)", "20260601")]
    pages = {
        1: list_body(page1_rows, page_no=1, total_page=2),
        2: list_body(page2_rows, page_no=2, total_page=2),
    }
    router = paged_router(pages)

    result = run_discovery(
        conn, tmp_path, router, start_date=date(2026, 5, 1), end_date=date(2026, 6, 30)
    )

    assert result.pages_fetched == 2
    assert result.rows_seen == 101
    assert len(result.new_filings) == 101
    assert conn.execute("SELECT COUNT(*) FROM l1b_filing").fetchone()[0] == 101
    requested_pages = [r.url.params["page_no"] for r in router.requests]
    assert requested_pages == ["1", "2"]
    for request in router.requests:
        assert request.url.params["page_count"] == "100"
        assert request.url.params["last_reprt_at"] == "Y"
        assert request.url.params["bgn_de"] == "20260501"
        assert request.url.params["end_de"] == "20260630"
        assert "corp_code" not in request.url.params
        assert request.url.params["crtfc_key"] == API_KEY  # wire only


def test_windows_split_at_three_month_api_cap(conn, tmp_path: Path) -> None:
    router = static_router(list_body([], status="013"))

    result = run_discovery(
        conn, tmp_path, router, start_date=date(2026, 1, 15), end_date=date(2026, 7, 30)
    )

    assert result.pages_fetched == 3
    assert result.new_filings == ()
    spans = [(r.url.params["bgn_de"], r.url.params["end_de"]) for r in router.requests]
    assert spans == [
        ("20260115", "20260414"),  # 3 months minus a day
        ("20260415", "20260714"),
        ("20260715", "20260730"),  # tail clipped to end_date
    ]


def test_corp_code_scoped_discovery_uses_single_window(conn, tmp_path: Path) -> None:
    seed_corporation(conn, CORP, "삼성전자(주)")
    body = list_body([filing_row("20250331000001", "사업보고서 (2024.12)", "20250331")])
    router = static_router(body)

    result = run_discovery(
        conn,
        tmp_path,
        router,
        start_date=date(2024, 1, 1),
        end_date=date(2026, 7, 30),
        corp_code=CORP,
        last_reprt_at=False,
    )

    assert len(result.new_filings) == 1
    assert len(router.requests) == 1  # no 3-month cap when corp_code is given
    params = router.requests[0].url.params
    assert params["bgn_de"] == "20240101"
    assert params["end_de"] == "20260730"
    assert params["corp_code"] == CORP
    assert params["last_reprt_at"] == "N"


# ---------------------------------------------------- amendment registration


def test_amendment_links_to_same_normalized_name_original(conn, tmp_path: Path) -> None:
    seed_corporation(conn, CORP, "삼성전자(주)")
    rows = [
        filing_row("20240330000002", "사업보고서 (2023.12)", "20240330"),
        filing_row("20250331000001", "사업보고서 (2024.12)", "20250331"),
        # no space after the prefix; normalization must equate the names
        filing_row("20250601000003", "[기재정정]사업보고서(2024.12)", "20250601"),
    ]
    router = static_router(list_body(rows))

    result = run_discovery(
        conn, tmp_path, router, start_date=date(2024, 1, 1), end_date=date(2024, 3, 31)
    )

    assert len(result.new_filings) == 3
    amendment = filing_by_receipt(conn, "20250601000003")
    assert amendment[5] == 1  # is_amendment
    assert amendment[6] == "20250331000001"  # amends the 2024 report, not 2023
    # the originals are not amendments
    assert filing_by_receipt(conn, "20250331000001")[5:] == (0, None)
    assert filing_by_receipt(conn, "20240330000002")[5:] == (0, None)


def test_amendment_chain_links_step_by_step(conn, tmp_path: Path) -> None:
    seed_corporation(conn, CORP, "삼성전자(주)")
    # deliberately reverse-chronological payload order; sorting must fix it
    rows = [
        filing_row("20250701000004", "[첨부정정]사업보고서 (2024.12)", "20250701"),
        filing_row("20250601000003", "[기재정정]사업보고서 (2024.12)", "20250601"),
        filing_row("20250331000001", "사업보고서 (2024.12)", "20250331"),
    ]
    router = static_router(list_body(rows))

    run_discovery(conn, tmp_path, router, start_date=date(2025, 1, 1), end_date=date(2025, 3, 31))

    first = filing_by_receipt(conn, "20250601000003")
    second = filing_by_receipt(conn, "20250701000004")
    assert first[5:] == (1, "20250331000001")
    assert second[5:] == (1, "20250601000003")  # nearest earlier = previous amendment


def test_amendment_without_candidate_never_guesses(conn, tmp_path: Path) -> None:
    seed_corporation(conn, CORP, "삼성전자(주)")
    rows = [
        filing_row("20240330000002", "사업보고서 (2023.12)", "20240330"),
        # no earlier 반기보고서 exists -> NULL link
        filing_row("20250831000005", "[첨부추가]반기보고서 (2025.06)", "20250831"),
        # no earlier 사업보고서 (2024.12) exists -> NULL link
        filing_row("20250601000006", "[정정명령부과]사업보고서 (2024.12)", "20250601"),
    ]
    router = static_router(list_body(rows))

    run_discovery(conn, tmp_path, router, start_date=date(2024, 1, 1), end_date=date(2024, 3, 31))

    half_year = filing_by_receipt(conn, "20250831000005")
    ordered = filing_by_receipt(conn, "20250601000006")
    assert half_year[5:] == (1, None)
    assert ordered[5:] == (1, None)


def test_registration_derives_report_code_and_business_year(conn, tmp_path: Path) -> None:
    seed_corporation(conn, CORP, "삼성전자(주)")
    rows = [
        filing_row("20260331000001", "사업보고서 (2025.12)", "20260331"),
        filing_row("20260515000002", "분기보고서 (2026.03)", "20260515"),
        filing_row("20260815000003", "반기보고서 (2026.06)", "20260815"),
        filing_row("20261115000004", "분기보고서 (2026.09)", "20261115"),
    ]
    router = static_router(list_body(rows))

    run_discovery(conn, tmp_path, router, start_date=date(2026, 1, 1), end_date=date(2026, 3, 31))

    slots = dict(
        conn.execute(
            "SELECT receipt_no, report_code || '/' || business_year FROM l1b_filing"
        ).fetchall()
    )
    assert slots == {
        "20260331000001": "11011/2025",
        "20260515000002": "11013/2026",
        "20260815000003": "11012/2026",
        "20261115000004": "11014/2026",
    }
    # report_name is stored verbatim, prefixes and all
    row = filing_by_receipt(conn, "20260331000001")
    assert row[3] == "사업보고서 (2025.12)"
    assert row[4] == "20260331"


# ------------------------------------------------- staleness / adversarial input


def test_second_discovery_run_returns_nothing_new(conn, tmp_path: Path) -> None:
    seed_corporation(conn, CORP, "삼성전자(주)")
    rows = [
        filing_row("20250331000001", "사업보고서 (2024.12)", "20250331"),
        filing_row("20250601000003", "[기재정정]사업보고서 (2024.12)", "20250601"),
    ]
    router = static_router(list_body(rows))

    first = run_discovery(
        conn, tmp_path, router, start_date=date(2025, 1, 1), end_date=date(2025, 3, 31)
    )
    second = run_discovery(
        conn, tmp_path / "second", router, start_date=date(2025, 1, 1), end_date=date(2025, 3, 31)
    )

    assert len(first.new_filings) == 2
    assert second.new_filings == ()  # stale state: nothing new to report
    assert second.already_known == 2
    assert conn.execute("SELECT COUNT(*) FROM l1b_filing").fetchone()[0] == 2  # no duplicates
    outcomes = conn.execute(
        "SELECT outcome FROM l1a_ingestion_run WHERE kind = 'filings' ORDER BY id"
    ).fetchall()
    assert outcomes == [("complete",), ("complete",)]


def test_duplicate_rcept_no_in_payload_is_deduped(conn, tmp_path: Path) -> None:
    seed_corporation(conn, CORP, "삼성전자(주)")
    row = filing_row("20250331000001", "사업보고서 (2024.12)", "20250331")
    router = static_router(list_body([row, dict(row)]))

    result = run_discovery(
        conn, tmp_path, router, start_date=date(2025, 1, 1), end_date=date(2025, 3, 31)
    )

    assert result.duplicates_in_payload == 1
    assert len(result.new_filings) == 1
    assert conn.execute("SELECT COUNT(*) FROM l1b_filing").fetchone()[0] == 1


def test_malformed_rows_do_not_fail_the_run(conn, tmp_path: Path) -> None:
    seed_corporation(conn, CORP, "삼성전자(주)")
    rows = [
        filing_row("20250331000001", "사업보고서 (2024.12)", "20250331"),
        {"corp_code": CORP, "rcept_no": "20250101000007", "rcept_dt": "20250101"},  # no report_nm
        filing_row("", "반기보고서 (2025.06)", "20250831"),  # blank rcept_no
    ]
    router = static_router(list_body(rows))

    result = run_discovery(
        conn, tmp_path, router, start_date=date(2025, 1, 1), end_date=date(2025, 3, 31)
    )

    assert result.skipped_malformed == 2
    assert len(result.new_filings) == 1
    assert conn.execute("SELECT COUNT(*) FROM l1b_filing").fetchone()[0] == 1


def test_non_periodic_reports_are_skipped(conn, tmp_path: Path) -> None:
    seed_corporation(conn, CORP, "삼성전자(주)")
    rows = [
        filing_row("20250101000007", "증권신고서(지분증권)", "20250101"),
        filing_row("20250102000008", "주요사항보고서(유상증자결정)", "20250102"),
        filing_row("20250331000001", "사업보고서 (2024.12)", "20250331"),
    ]
    router = static_router(list_body(rows))

    result = run_discovery(
        conn, tmp_path, router, start_date=date(2025, 1, 1), end_date=date(2025, 3, 31)
    )

    assert result.skipped_non_periodic == 2
    assert len(result.new_filings) == 1
    assert conn.execute("SELECT report_code FROM l1b_filing").fetchone()[0] == "11011"


def test_unknown_corporation_is_skipped(conn, tmp_path: Path) -> None:
    seed_corporation(conn, CORP, "삼성전자(주)")
    rows = [
        filing_row("20250331000001", "사업보고서 (2024.12)", "20250331", corp_code="99999999"),
        filing_row("20250331000002", "사업보고서 (2024.12)", "20250331", corp_code=CORP),
    ]
    router = static_router(list_body(rows))

    result = run_discovery(
        conn, tmp_path, router, start_date=date(2025, 1, 1), end_date=date(2025, 3, 31)
    )

    assert result.skipped_unknown_corp == 1
    assert [filing.corp_code for filing in result.new_filings] == [CORP]
    assert conn.execute("SELECT COUNT(*) FROM l1b_filing").fetchone()[0] == 1


def test_multiple_corporations_link_independently(conn, tmp_path: Path) -> None:
    seed_corporation(conn, CORP, "삼성전자(주)")
    seed_corporation(conn, CORP2, "에스케이하이닉스(주)")
    rows = [
        filing_row("20250331000001", "사업보고서 (2024.12)", "20250331", corp_code=CORP),
        # same normalized name + earlier date, but a DIFFERENT corp: not a candidate
        filing_row("20250330000009", "사업보고서 (2024.12)", "20250330", corp_code=CORP2),
        filing_row("20250601000003", "[기재정정]사업보고서 (2024.12)", "20250601", corp_code=CORP),
    ]
    router = static_router(list_body(rows))

    run_discovery(conn, tmp_path, router, start_date=date(2025, 1, 1), end_date=date(2025, 3, 31))

    amendment = filing_by_receipt(conn, "20250601000003")
    assert amendment[6] == "20250331000001"  # same-corp original only


# ------------------------------------------------------- raw preservation


def test_list_raws_are_preserved_with_page_revision_token(conn, tmp_path: Path) -> None:
    seed_corporation(conn, CORP, "삼성전자(주)")
    rows = [
        filing_row("20250331000001", "사업보고서 (2024.12)", "20250331"),
        filing_row("20250601000003", "[기재정정]사업보고서 (2024.12)", "20250601"),
    ]
    body = list_body(rows)
    router = static_router(body)
    settings = make_settings(tmp_path)
    client = make_client(router)
    store = RawFileStore(conn)

    discover_filings(
        conn,
        client,
        store,
        settings,
        start_date=date(2025, 1, 1),
        end_date=date(2025, 3, 31),
        today=FIXED_DAY,
    )

    raw = conn.execute(
        "SELECT file_path, storage_codec, payload_sha256, revision_token, request_json,"
        " vendor_status FROM l1a_raw_file WHERE endpoint = 'list.json'"
    ).fetchone()
    path = Path(raw[0])
    assert path.parent == settings.l1_dart_filings_dir
    assert path.name.startswith("list_") and path.name.endswith(".json.gz")
    assert raw[1] == "gzip"
    assert gzip.decompress(path.read_bytes()) == body  # exact original bytes
    assert raw[2] == hashlib.sha256(body).hexdigest()
    assert raw[3] == "20250601000003"  # highest rcept_no on the page
    assert API_KEY not in raw[4]
    assert raw[5] == "000"
    # normalization bookkeeping
    outcome = conn.execute(
        "SELECT outcome FROM l1a_normalization_run WHERE raw_file_id ="
        " (SELECT id FROM l1a_raw_file WHERE endpoint = 'list.json')"
    ).fetchone()
    assert outcome[0] == "data"


# ---------------------------------------------------- downstream cache bypass


def test_new_amendment_changes_revision_token_and_bypasses_cache(
    conn, tmp_path: Path
) -> None:
    seed_corporation(conn, CORP, "삼성전자(주)")
    settings = make_settings(tmp_path)
    store = RawFileStore(conn)
    conn.execute(
        "INSERT INTO l1a_ingestion_run (source, kind, started_at)"
        " VALUES ('dart', 'financials', '2026-07-30T00:00:00.000Z')"
    )
    conn.commit()
    fin_params = {"corp_code": CORP, "bsns_year": "2024", "reprt_code": "11011"}
    fingerprint = request_fingerprint(fin_params)

    def save_financial_raw(revision_token: str) -> None:
        payload_body = json.dumps({"status": "000", "list": []}).encode("utf-8")

        store.save(
            ingestion_run_id=1,
            source="dart",
            endpoint="fnlttSinglAcntAll.json",
            params=fin_params,
            payload=FetchedPayload(
                endpoint="fnlttSinglAcntAll.json",
                params=fin_params,
                body=payload_body,
                http_status=200,
                vendor_status="000",
                vendor_message="OK",
                requested_at="2026-07-30T00:00:01.000Z",
                received_at="2026-07-30T00:00:02.000Z",
            ),
            directory=settings.l1_dart_financials_dir / CORP / "2024",
            filename=f"11011_CFS_{revision_token}.json.gz",
            codec="gzip",
            revision_token=revision_token,
        )

    # discovery run 1: the original filing; downstream ingests under its token
    original_only = static_router(
        list_body([filing_row("20250331000001", "사업보고서 (2024.12)", "20250331")])
    )
    first = run_discovery(
        conn, tmp_path, original_only, start_date=date(2025, 1, 1), end_date=date(2025, 3, 31)
    )
    old_token = first.new_filings[0].revision_token
    assert latest_filing_revision_token(conn, CORP, "2024", "11011") == old_token
    save_financial_raw(old_token)
    assert store.find("dart", "fnlttSinglAcntAll.json", fingerprint, revision_token=old_token)
    # legacy unconstrained lookup still works (corplist/company behavior)
    assert store.find("dart", "fnlttSinglAcntAll.json", fingerprint) is not None

    # discovery run 2: an amendment appears -> new revision token
    amended = static_router(
        list_body(
            [
                filing_row("20250331000001", "사업보고서 (2024.12)", "20250331"),
                filing_row("20250601000003", "[기재정정]사업보고서 (2024.12)", "20250601"),
            ]
        )
    )
    second = run_discovery(
        conn, tmp_path / "second", amended, start_date=date(2025, 1, 1), end_date=date(2025, 3, 31)
    )
    assert [f.receipt_no for f in second.new_filings] == ["20250601000003"]
    new_token = latest_filing_revision_token(conn, CORP, "2024", "11011")
    assert new_token == "20250601000003" != old_token
    # the raw cached under the original receipt no longer matches: cache bypass
    cached = store.find("dart", "fnlttSinglAcntAll.json", fingerprint, revision_token=new_token)
    assert cached is None


# ------------------------------------------------------------- vendor quota


def test_quota_exhaustion_stops_discovery_cleanly(conn, tmp_path: Path) -> None:
    responses = iter(
        (
            list_body([], status="013"),
            json.dumps({"status": "020", "message": "사용한도 초과"}).encode(),
        )
    )
    router = Router().add(
        "/api/list.json", lambda request: httpx.Response(200, content=next(responses))
    )

    result = run_discovery(
        conn,
        tmp_path,
        router,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 6, 30),
    )

    assert result.quota_exhausted is True
    assert result.pages_fetched == 1
    assert len(router.requests) == 2
    outcome = conn.execute(
        "SELECT outcome FROM l1a_ingestion_run WHERE kind = 'filings'"
    ).fetchone()
    assert outcome[0] == "quota_exhausted"
