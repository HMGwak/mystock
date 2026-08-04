"""DART Layer 1a: three different resume/write patterns, one per endpoint."""

from __future__ import annotations

import json
import zipfile
from datetime import date
from io import BytesIO
from pathlib import Path

import httpx
import pytest

from mystock.l1a.dart.client import (
    COMPANY_FIELDS,
    CORP_FIELDS,
    FINANCIAL_FIELDS,
    DartClient,
    DartError,
    DartQuotaExhausted,
    Row,
    parse_corp_list_zip,
    parse_envelope,
    parse_flat_envelope,
)
from mystock.l1a.dart.load import (
    known_rcept_no,
    load_company,
    load_corp_list,
    load_financials,
)
from mystock.manage.connection import open_layer1a

DAY = date(2026, 7, 31)

CORP_ENTRY = {
    "corp_code": "00434003",
    "corp_name": "다코",
    "corp_eng_name": "Daco corporation",
    "stock_code": " ",  # unlisted sentinel: a literal space
    "modify_date": "20170630",
}

COMPANY_ROW = {
    "corp_code": "00100258",
    "corp_name": "(주)에스마크",
    "corp_name_eng": "SMARK CO.,LTD",
    "stock_name": "에스마크",
    "stock_code": "030270",
    "ceo_nm": "신희주",
    "corp_cls": "E",
    "jurir_no": "1511110001366",
    "bizr_no": "3038103040",
    "adres": "충청북도 충주시  가주농공2길 21",
    "hm_url": "www.s-mark.co.kr",
    "ir_url": "",
    "phn_no": "02  -757 -9171",
    "fax_no": "02-757-9179",
    "induty_code": "13101",
    "est_dt": "19860528",
    "acc_mt": "12",
}

FINANCIAL_ROW = {
    "rcept_no": "20260310002820",
    "reprt_code": "11011",
    "bsns_year": "2025",
    "corp_code": "00126380",
    "sj_div": "BS",
    "sj_nm": "재무상태표",
    "account_id": "ifrs-full_Assets",
    "account_nm": "자산총계",
    "account_detail": "-",
    "thstrm_nm": "제 57 기",
    "thstrm_amount": "566942110000000",
    "frmtrm_nm": "제 56 기",
    "frmtrm_amount": "514531948000000",
    "bfefrmtrm_nm": "제 55 기",
    "bfefrmtrm_amount": "455905980000000",
    "ord": "7",
    "currency": "KRW",
    # frmtrm_q_nm / frmtrm_q_amount / thstrm_add_amount / frmtrm_add_amount
    # intentionally absent - one of the real key-set variants.
}


def _envelope(status: str, message: str, rows: list[Row] | None = None) -> bytes:
    payload: dict[str, object] = {"status": status, "message": message}
    if rows is not None:
        payload["list"] = rows
    return json.dumps(payload, ensure_ascii=False).encode()


def _corp_zip() -> bytes:
    xml = (
        "<?xml version='1.0' encoding='UTF-8'?><result>"
        + "".join(
            f"<list><corp_code>{e['corp_code']}</corp_code>"
            f"<corp_name>{e['corp_name']}</corp_name>"
            f"<corp_eng_name>{e['corp_eng_name']}</corp_eng_name>"
            f"<stock_code>{e['stock_code']}</stock_code>"
            f"<modify_date>{e['modify_date']}</modify_date></list>"
            for e in [CORP_ENTRY]
        )
        + "</result>"
    )
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("CORPCODE.xml", xml)
    return buf.getvalue()


@pytest.fixture
def conn(tmp_path: Path):
    connection = open_layer1a(tmp_path / "db" / "layer1a.db")
    yield connection
    connection.close()


# --- dart_corp: latest-per-corp_code, only-changed writes -------------------


def test_corp_list_round_trip(conn) -> None:
    fetch_id, changed = load_corp_list(conn, [CORP_ENTRY], as_of=DAY)
    assert changed == 1
    row = conn.execute(
        f"SELECT {', '.join(CORP_FIELDS)} FROM dart_corp WHERE corp_code = ?",
        (CORP_ENTRY["corp_code"],),
    ).fetchone()
    for field, value in zip(CORP_FIELDS, row, strict=True):
        assert value == CORP_ENTRY[field], field
    assert conn.execute("SELECT fetch_id FROM dart_corp").fetchone()[0] == fetch_id


def test_unlisted_stock_code_sentinel_is_a_literal_space(conn) -> None:
    load_corp_list(conn, [CORP_ENTRY], as_of=DAY)
    row = conn.execute("SELECT stock_code FROM dart_corp").fetchone()
    assert row["stock_code"] == " "


def test_unchanged_reload_writes_nothing(conn) -> None:
    load_corp_list(conn, [CORP_ENTRY], as_of=DAY)
    _fetch_id, changed = load_corp_list(conn, [CORP_ENTRY], as_of=date(2026, 8, 1))
    assert changed == 0
    assert conn.execute("SELECT COUNT(*) FROM dart_corp").fetchone()[0] == 1


def test_changed_modify_date_triggers_a_write(conn) -> None:
    load_corp_list(conn, [CORP_ENTRY], as_of=DAY)
    updated = {**CORP_ENTRY, "modify_date": "20260801", "corp_name": "다코개명"}
    _fetch_id, changed = load_corp_list(conn, [updated], as_of=date(2026, 8, 1))
    assert changed == 1
    row = conn.execute("SELECT corp_name, modify_date FROM dart_corp").fetchone()
    assert row["corp_name"] == "다코개명"
    assert row["modify_date"] == "20260801"


def test_118k_roster_only_rewrites_the_handful_that_changed(conn) -> None:
    """A full pull never accumulates - the whole point of the design."""
    roster = [
        {**CORP_ENTRY, "corp_code": f"{i:08d}", "modify_date": "20260101"} for i in range(200)
    ]
    load_corp_list(conn, roster, as_of=DAY)
    assert conn.execute("SELECT COUNT(*) FROM dart_corp").fetchone()[0] == 200

    roster[5] = {**roster[5], "modify_date": "20260801"}
    _fetch_id, changed = load_corp_list(conn, roster, as_of=date(2026, 8, 1))
    assert changed == 1
    assert conn.execute("SELECT COUNT(*) FROM dart_corp").fetchone()[0] == 200


def test_corp_list_fetch_is_upserted_per_day(conn) -> None:
    """Same as_of resumes onto one fetch row; a new day gets a new one."""
    first_id, _ = load_corp_list(conn, [CORP_ENTRY], as_of=DAY)
    second_id, _ = load_corp_list(conn, [CORP_ENTRY], as_of=DAY)
    assert first_id == second_id
    third_id, _ = load_corp_list(conn, [CORP_ENTRY], as_of=date(2026, 8, 1))
    assert third_id != first_id
    assert conn.execute(
        "SELECT COUNT(*) FROM fetch WHERE endpoint='corpCode.xml'"
    ).fetchone()[0] == 2


# --- dart_company: a new row every fetch ------------------------------------


def test_company_round_trip(conn) -> None:
    load_company(
        conn, COMPANY_ROW["corp_code"], COMPANY_ROW, as_of=DAY, api_status="000", api_message="정상"
    )
    row = conn.execute(
        f"SELECT {', '.join(COMPANY_FIELDS)} FROM dart_company"
    ).fetchone()
    for field, value in zip(COMPANY_FIELDS, row, strict=True):
        assert value == COMPANY_ROW[field], field


def test_company_empty_ir_url_is_empty_not_null(conn) -> None:
    load_company(
        conn, COMPANY_ROW["corp_code"], COMPANY_ROW, as_of=DAY, api_status="000", api_message="정상"
    )
    row = conn.execute("SELECT ir_url FROM dart_company").fetchone()
    assert row["ir_url"] == ""
    assert row["ir_url"] is not None


def test_company_same_day_refetch_resumes_no_new_row(conn) -> None:
    first_id = load_company(
        conn, COMPANY_ROW["corp_code"], COMPANY_ROW, as_of=DAY, api_status="000", api_message="정상"
    )
    second_id = load_company(
        conn, COMPANY_ROW["corp_code"], COMPANY_ROW, as_of=DAY, api_status="000", api_message="정상"
    )
    assert first_id == second_id
    assert conn.execute("SELECT COUNT(*) FROM dart_company").fetchone()[0] == 1


def test_company_different_day_refetch_keeps_history(conn) -> None:
    """A profile change over time is preserved as a new row, not overwritten."""
    load_company(
        conn, COMPANY_ROW["corp_code"], COMPANY_ROW, as_of=DAY, api_status="000", api_message="정상"
    )
    moved = {**COMPANY_ROW, "adres": "서울특별시 강남구 테스트로 1"}
    load_company(
        conn,
        COMPANY_ROW["corp_code"],
        moved,
        as_of=date(2026, 8, 1),
        api_status="000",
        api_message="정상",
    )
    rows = conn.execute(
        "SELECT adres FROM dart_company WHERE corp_code = ? ORDER BY fetch_id",
        (COMPANY_ROW["corp_code"],),
    ).fetchall()
    assert [r["adres"] for r in rows] == [COMPANY_ROW["adres"], moved["adres"]]


def test_company_013_no_data_records_fetch_without_a_row(conn) -> None:
    load_company(
        conn, "00999999", {}, as_of=DAY, api_status="013", api_message="조회된 데이타가 없습니다."
    )
    assert conn.execute("SELECT COUNT(*) FROM dart_company").fetchone()[0] == 0
    fetch_row = conn.execute(
        "SELECT api_status, api_message FROM fetch WHERE endpoint='company.json'"
    ).fetchone()
    assert fetch_row["api_status"] == "013"


# --- dart_financial_row: always append ---------------------------------------


def test_financial_row_round_trip(conn) -> None:
    load_financials(
        conn,
        corp_code=FINANCIAL_ROW["corp_code"],
        bsns_year=FINANCIAL_ROW["bsns_year"],
        reprt_code=FINANCIAL_ROW["reprt_code"],
        fs_div="CFS",
        rows=[FINANCIAL_ROW],
        api_status="000",
        api_message="정상",
    )
    account_cols = ", ".join(
        f"a.{c}" for c in ("account_id", "account_nm", "account_detail")
    )
    other_cols = ", ".join(
        f"r.{c}"
        for c in FINANCIAL_FIELDS
        if c not in ("account_id", "account_nm", "account_detail")
    )
    row = conn.execute(
        f"SELECT r.response_pos, r.fs_div, {account_cols}, {other_cols}"
        " FROM dart_financial_row r"
        " JOIN dart_account a ON a.account_pk = r.account_pk"
    ).fetchone()
    assert row["response_pos"] == 0
    assert row["fs_div"] == "CFS"
    for field in FINANCIAL_FIELDS:
        assert row[field] == FINANCIAL_ROW.get(field), field


def test_absent_field_is_null_present_empty_stays_empty(conn) -> None:
    """frmtrm_q_amount is absent from this variant; account_detail is a literal '-'."""
    load_financials(
        conn,
        corp_code=FINANCIAL_ROW["corp_code"],
        bsns_year=FINANCIAL_ROW["bsns_year"],
        reprt_code=FINANCIAL_ROW["reprt_code"],
        fs_div="CFS",
        rows=[FINANCIAL_ROW],
        api_status="000",
        api_message="정상",
    )
    row = conn.execute(
        "SELECT frmtrm_q_amount, a.account_detail FROM dart_financial_row r"
        " JOIN dart_account a ON a.account_pk = r.account_pk"
    ).fetchone()
    assert row["frmtrm_q_amount"] is None
    assert row["account_detail"] == "-"


def test_unstandard_account_sentinel_preserved_verbatim(conn) -> None:
    row = {**FINANCIAL_ROW, "account_id": "-표준계정코드 미사용-"}
    load_financials(
        conn,
        corp_code=row["corp_code"],
        bsns_year=row["bsns_year"],
        reprt_code=row["reprt_code"],
        fs_div="CFS",
        rows=[row],
        api_status="000",
        api_message="정상",
    )
    stored = conn.execute(
        "SELECT a.account_id FROM dart_financial_row r"
        " JOIN dart_account a ON a.account_pk = r.account_pk"
    ).fetchone()
    assert stored["account_id"] == "-표준계정코드 미사용-"


def test_no_data_013_writes_a_fetch_row_and_zero_facts(conn) -> None:
    _fetch_id, written = load_financials(
        conn,
        corp_code="00999999",
        bsns_year="2025",
        reprt_code="11011",
        fs_div="CFS",
        rows=[],
        api_status="013",
        api_message="조회된 데이타가 없습니다.",
    )
    assert written == 0
    assert conn.execute("SELECT COUNT(*) FROM dart_financial_row").fetchone()[0] == 0
    fetch_row = conn.execute(
        "SELECT api_status FROM fetch WHERE endpoint='fnlttSinglAcntAll.json'"
    ).fetchone()
    assert fetch_row["api_status"] == "013"


def test_same_params_refetch_always_appends_a_new_fetch_row(conn) -> None:
    """The one place DART breaks the KRX resume pattern: corrections happen."""
    load_financials(
        conn,
        corp_code=FINANCIAL_ROW["corp_code"],
        bsns_year=FINANCIAL_ROW["bsns_year"],
        reprt_code=FINANCIAL_ROW["reprt_code"],
        fs_div="CFS",
        rows=[FINANCIAL_ROW],
        api_status="000",
        api_message="정상",
    )
    corrected = {**FINANCIAL_ROW, "rcept_no": "20260401000001", "thstrm_amount": "999999999"}
    load_financials(
        conn,
        corp_code=corrected["corp_code"],
        bsns_year=corrected["bsns_year"],
        reprt_code=corrected["reprt_code"],
        fs_div="CFS",
        rows=[corrected],
        api_status="000",
        api_message="정상",
    )
    fetches = conn.execute(
        "SELECT COUNT(*) FROM fetch WHERE endpoint='fnlttSinglAcntAll.json'"
    ).fetchone()[0]
    assert fetches == 2  # never upserted onto one row, per the partial index

    rcept_nos = {
        r[0]
        for r in conn.execute("SELECT DISTINCT rcept_no FROM dart_financial_row")
    }
    assert rcept_nos == {FINANCIAL_ROW["rcept_no"], corrected["rcept_no"]}  # original preserved


def test_reloading_the_same_raw_file_is_a_no_op(conn) -> None:
    """Reloading an already-loaded raw file must not duplicate rows.

    Distinct from the correction case above: same params AND same raw_file
    means "I already have exactly this", not "the API might disagree now".
    """
    first_id, first_written = load_financials(
        conn,
        corp_code=FINANCIAL_ROW["corp_code"],
        bsns_year=FINANCIAL_ROW["bsns_year"],
        reprt_code=FINANCIAL_ROW["reprt_code"],
        fs_div="CFS",
        rows=[FINANCIAL_ROW],
        api_status="000",
        api_message="정상",
        raw_file="dart/financials/00126380/2025/11011_CFS_20260310002820.json.gz",
    )
    second_id, second_written = load_financials(
        conn,
        corp_code=FINANCIAL_ROW["corp_code"],
        bsns_year=FINANCIAL_ROW["bsns_year"],
        reprt_code=FINANCIAL_ROW["reprt_code"],
        fs_div="CFS",
        rows=[FINANCIAL_ROW],
        api_status="000",
        api_message="정상",
        raw_file="dart/financials/00126380/2025/11011_CFS_20260310002820.json.gz",
    )
    assert second_id == first_id
    assert second_written == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM fetch WHERE endpoint='fnlttSinglAcntAll.json'"
    ).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM dart_financial_row").fetchone()[0] == len(
        [FINANCIAL_ROW]
    )
    assert first_written == 1


def test_correction_with_a_different_raw_file_still_appends(conn) -> None:
    """A real correction writes a NEW raw file (rcept_no differs in the name),
    so it clears the raw_file check and appends - unlike the no-op above."""
    load_financials(
        conn,
        corp_code=FINANCIAL_ROW["corp_code"],
        bsns_year=FINANCIAL_ROW["bsns_year"],
        reprt_code=FINANCIAL_ROW["reprt_code"],
        fs_div="CFS",
        rows=[FINANCIAL_ROW],
        api_status="000",
        api_message="정상",
        raw_file="dart/financials/00126380/2025/11011_CFS_20260310002820.json.gz",
    )
    corrected = {**FINANCIAL_ROW, "rcept_no": "20260401000001"}
    load_financials(
        conn,
        corp_code=corrected["corp_code"],
        bsns_year=corrected["bsns_year"],
        reprt_code=corrected["reprt_code"],
        fs_div="CFS",
        rows=[corrected],
        api_status="000",
        api_message="정상",
        raw_file="dart/financials/00126380/2025/11011_CFS_20260401000001.json.gz",
    )
    assert conn.execute(
        "SELECT COUNT(*) FROM fetch WHERE endpoint='fnlttSinglAcntAll.json'"
    ).fetchone()[0] == 2


def test_known_rcept_no_is_the_resume_check(conn) -> None:
    assert known_rcept_no(conn, FINANCIAL_ROW["corp_code"], "2025", "11011") == set()
    load_financials(
        conn,
        corp_code=FINANCIAL_ROW["corp_code"],
        bsns_year=FINANCIAL_ROW["bsns_year"],
        reprt_code=FINANCIAL_ROW["reprt_code"],
        fs_div="CFS",
        rows=[FINANCIAL_ROW],
        api_status="000",
        api_message="정상",
    )
    assert known_rcept_no(conn, FINANCIAL_ROW["corp_code"], "2025", "11011") == {
        FINANCIAL_ROW["rcept_no"]
    }


def test_multi_row_response_positions_are_sequential(conn) -> None:
    rows = [{**FINANCIAL_ROW, "account_nm": f"계정{i}"} for i in range(5)]
    load_financials(
        conn,
        corp_code=FINANCIAL_ROW["corp_code"],
        bsns_year=FINANCIAL_ROW["bsns_year"],
        reprt_code=FINANCIAL_ROW["reprt_code"],
        fs_div="OFS",
        rows=rows,
        api_status="000",
        api_message="정상",
    )
    positions = [
        r[0]
        for r in conn.execute(
            "SELECT response_pos FROM dart_financial_row ORDER BY response_pos"
        )
    ]
    assert positions == [0, 1, 2, 3, 4]


# --- client -------------------------------------------------------------


def test_parse_corp_list_zip() -> None:
    assert parse_corp_list_zip(_corp_zip()) == [CORP_ENTRY]


def test_parse_flat_envelope_on_success() -> None:
    body = json.dumps(
        {"status": "000", "message": "정상", **COMPANY_ROW}, ensure_ascii=False
    ).encode()
    status, _message, row = parse_flat_envelope(body, COMPANY_FIELDS)
    assert status == "000"
    assert row == COMPANY_ROW


def test_parse_flat_envelope_on_no_data() -> None:
    body = _envelope("013", "조회된 데이타가 없습니다.")
    status, _message, row = parse_flat_envelope(body, COMPANY_FIELDS)
    assert status == "013"
    assert row == {}


def test_parse_envelope_absent_list_on_013() -> None:
    body = _envelope("013", "조회된 데이타가 없습니다.")
    status, _message, rows = parse_envelope(body, FINANCIAL_FIELDS)
    assert status == "013"
    assert rows == []


def test_parse_envelope_keeps_fields_verbatim() -> None:
    body = _envelope("000", "정상", [FINANCIAL_ROW])
    _status, _message, rows = parse_envelope(body, FINANCIAL_FIELDS)
    assert rows == [FINANCIAL_ROW]


def test_client_company_quota_exhausted_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_envelope("020", "일일 사용 한도 초과"))

    with DartClient("key", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(DartQuotaExhausted):
            client.fetch_company("00126380")


def test_client_sends_crtfc_key_on_every_call() -> None:
    seen: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["key"] = request.url.params.get("crtfc_key")
        return httpx.Response(200, content=_corp_zip())

    with DartClient("secret", transport=httpx.MockTransport(handler)) as client:
        client.fetch_corp_list()
    assert seen["key"] == "secret"


def test_client_fetch_company_parses_flat_envelope() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=json.dumps(
                {"status": "000", "message": "정상", **COMPANY_ROW}, ensure_ascii=False
            ).encode(),
        )

    with DartClient("key", transport=httpx.MockTransport(handler)) as client:
        response = client.fetch_company(COMPANY_ROW["corp_code"])
    assert response.rows == [COMPANY_ROW]


def test_client_rejects_non_json() -> None:
    with pytest.raises(DartError, match="not JSON"):
        parse_envelope(b"<html>", FINANCIAL_FIELDS)
