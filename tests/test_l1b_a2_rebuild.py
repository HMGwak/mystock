"""A2 L1b derivation is deterministic and requires no network access."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from mystock.l1a.dart.load import (
    load_company,
    load_corp_list,
    load_filing_page,
    load_financials,
)
from mystock.l1a.krx.client import ENDPOINTS
from mystock.l1a.krx.load import load_day
from mystock.l1b.accounts import derive_accounts
from mystock.l1b.corporation import derive_corporation
from mystock.l1b.filing import derive_filing
from mystock.l1b.fiscal_calendar import derive_fiscal_calendar
from mystock.l1b.identity_audit import derive_identity_audit
from mystock.l1b.market_cap import derive_market_cap
from mystock.l1b.price import derive_price
from mystock.manage.connection import open_layer1a, open_layer1b


def _company() -> dict[str, str]:
    return {
        "corp_code": "c1",
        "corp_name": "X",
        "corp_name_eng": "X",
        "stock_name": "X",
        "stock_code": "005930",
        "ceo_nm": "",
        "corp_cls": "Y",
        "jurir_no": "",
        "bizr_no": "",
        "adres": "",
        "hm_url": "",
        "ir_url": "",
        "phn_no": "",
        "fax_no": "",
        "induty_code": "010",
        "est_dt": "",
        "acc_mt": "12",
    }


def _financial() -> dict[str, str]:
    return {
        "rcept_no": "r1",
        "reprt_code": "11011",
        "bsns_year": "2025",
        "corp_code": "c1",
        "sj_div": "IS",
        "sj_nm": "",
        "account_id": "ifrs-full_ProfitLoss",
        "account_nm": "",
        "account_detail": "",
        "thstrm_nm": "",
        "thstrm_amount": "10",
        "thstrm_add_amount": "",
        "frmtrm_nm": "",
        "frmtrm_amount": "",
        "frmtrm_add_amount": "",
        "frmtrm_q_nm": "",
        "frmtrm_q_amount": "",
        "bfefrmtrm_nm": "",
        "bfefrmtrm_amount": "",
        "ord": "1",
        "currency": "KRW",
    }


def _quote() -> dict[str, str]:
    return {
        "BAS_DD": "20260731",
        "ISU_CD": "005930",
        "ISU_NM": "X",
        "MKT_NM": "KOSPI",
        "SECT_TP_NM": "",
        "TDD_CLSPRC": "100",
        "CMPPREVDD_PRC": "0",
        "FLUC_RT": "0",
        "TDD_OPNPRC": "100",
        "TDD_HGPRC": "100",
        "TDD_LWPRC": "100",
        "ACC_TRDVOL": "1",
        "ACC_TRDVAL": "100",
        "MKTCAP": "100",
        "LIST_SHRS": "1",
    }


def _build(l1b, l1a_path: Path) -> dict[str, list[tuple[object, ...]]]:
    derive_price(l1b, l1a_path)
    derive_corporation(l1b, l1a_path)
    derive_fiscal_calendar(l1b, l1a_path)
    derive_identity_audit(l1b, l1a_path)
    derive_filing(l1b, l1a_path)
    derive_accounts(l1b, l1a_path)
    derive_market_cap(l1b, l1a_path)
    tables = (
        "fiscal_period",
        "filing",
        "financial_provenance",
        "fs_is",
        "market_cap_daily",
        "financial_quarantine",
    )
    return {
        table: [tuple(row) for row in l1b.execute(f"SELECT * FROM {table} ORDER BY 1, 2, 3")]
        for table in tables
    }


def test_new_l1b_rebuild_is_deterministic_without_network(tmp_path: Path) -> None:
    l1a_path = tmp_path / "a.db"
    l1a = open_layer1a(l1a_path)
    try:
        load_day(
            l1a,
            market="KOSPI",
            bas_dd=date(2026, 7, 31),
            endpoint=ENDPOINTS["KOSPI"],
            params={"basDd": "20260731"},
            rows=[_quote()],
        )
        load_corp_list(
            l1a,
            [
                {
                    "corp_code": "c1",
                    "corp_name": "X",
                    "corp_eng_name": "X",
                    "stock_code": "005930",
                    "modify_date": "20260101",
                }
            ],
            as_of=date(2026, 7, 31),
        )
        load_company(
            l1a, "c1", _company(), as_of=date(2026, 7, 31), api_status="000", api_message="ok"
        )
        load_filing_page(
            l1a,
            [
                {
                    "rcept_no": "r1",
                    "corp_code": "c1",
                    "corp_name": "X",
                    "stock_code": "005930",
                    "corp_cls": "Y",
                    "report_nm": "사업보고서 (2025.12)",
                    "flr_nm": "",
                    "rcept_dt": "20260301",
                    "rm": "",
                }
            ],
            bgn_de="20260101",
            end_de="20261231",
            page_no=1,
            page_count=100,
            corp_code=None,
            last_reprt_at=None,
            api_status="000",
            api_message="ok",
        )
        load_financials(
            l1a,
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
            fs_div="OFS",
            rows=[_financial()],
            api_status="000",
            api_message="ok",
            http_status=200,
            raw_file="raw/financial.json.gz",
        )
        l1a.commit()
    finally:
        l1a.close()

    first = open_layer1b(tmp_path / "b1.db")
    second = open_layer1b(tmp_path / "b2.db")
    try:
        assert _build(first, l1a_path) == _build(second, l1a_path)
    finally:
        first.close()
        second.close()


def test_incremental_build_matches_full_rebuild(tmp_path: Path) -> None:
    l1a_path = tmp_path / "l1a.db"
    l1a = open_layer1a(l1a_path)
    for day in (date(2026, 7, 30), date(2026, 7, 31)):
        load_day(
            l1a,
            market="KOSPI",
            bas_dd=day,
            endpoint=ENDPOINTS["KOSPI"],
            params={"basDd": day.strftime("%Y%m%d")},
            rows=[_quote()],
        )
    load_corp_list(
        l1a,
        [
            {
                "corp_code": "c1",
                "corp_name": "X",
                "corp_eng_name": "X",
                "stock_code": "005930",
                "modify_date": "20260101",
            }
        ],
        as_of=date(2026, 7, 31),
    )
    load_company(
        l1a, "c1", _company(), as_of=date(2026, 7, 31), api_status="000", api_message="ok"
    )
    l1a.close()

    def build(conn, *, full: bool) -> None:
        derive_corporation(conn, l1a_path)
        derive_price(conn, l1a_path, full=full)
        derive_market_cap(conn, l1a_path, full=full)

    full_db = open_layer1b(tmp_path / "full.db")
    build(full_db, full=True)
    incremental = open_layer1b(tmp_path / "inc.db")
    build(incremental, full=False)

    for table in ("price_daily", "market_cap_daily"):
        full_rows = full_db.execute(f"SELECT * FROM {table} ORDER BY 1,2").fetchall()
        inc_rows = incremental.execute(
            f"SELECT * FROM {table} ORDER BY 1,2"
        ).fetchall()
        assert inc_rows == full_rows

    before = incremental.execute("SELECT COUNT(*) FROM price_daily").fetchone()[0]
    build(incremental, full=False)
    after = incremental.execute("SELECT COUNT(*) FROM price_daily").fetchone()[0]
    assert after == before


def test_rate_daily_keeps_only_nominal_ktb_benchmarks(tmp_path: Path) -> None:
    from mystock.l1b.rates import derive_rate_daily

    l1a_path = tmp_path / "l1a.db"
    l1a = open_layer1a(l1a_path)
    l1a.execute(
        "INSERT INTO fetch (source, endpoint, params_json, fetched_at) "
        "VALUES ('krx','bon/kts_bydd_trd','{}','2025-12-30T00:00:00Z')"
    )
    l1a.execute(
        "INSERT INTO krx_bond_daily"
        " VALUES (1,'20251230','KR1','국고03250-3512(25-11)','지표',100,3.385)"
    )
    l1a.execute(
        "INSERT INTO krx_bond_daily"
        " VALUES (1,'20251230','KR2','물가00750-3406(24-6)','지표',100,0.959)"
    )
    l1a.execute(
        "INSERT INTO krx_bond_daily"
        " VALUES (1,'20251230','KR3','국고02750-2812(25-10)','지표',100,2.952)"
    )
    l1a.commit()
    l1a.close()

    l1b = open_layer1b(tmp_path / "l1b.db")
    written = derive_rate_daily(l1b, l1a_path)
    rows = [
        tuple(row)
        for row in l1b.execute(
            "SELECT rate_type, trade_date, yield, isu_cd FROM rate_daily ORDER BY 1"
        ).fetchall()
    ]

    assert written == 2
    assert rows == [
        ("KTB10Y", "2025-12-30", 0.03385, "KR1"),
        ("KTB3Y", "2025-12-30", 0.02952, "KR3"),
    ]
