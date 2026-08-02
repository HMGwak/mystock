"""Layer 1b derive: price + corp roster, both filtered by the same join and
both readable straight off layer1a.db with no API calls."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from mystock.db.derive.corporation import derive_corporation
from mystock.db.derive.market_cap import derive_market_cap
from mystock.db.derive.price import derive_price
from mystock.db.ingestion.dart.load import load_company, load_corp_list
from mystock.db.ingestion.krx.client import ENDPOINTS
from mystock.db.ingestion.krx.load import load_day
from mystock.db.storage.connection import open_layer1a, open_layer1b

DAY = date(2026, 7, 31)

COMMON_ROW = {
    "BAS_DD": "20260731",
    "ISU_CD": "005930",
    "ISU_NM": "삼성전자",
    "MKT_NM": "KOSPI",
    "SECT_TP_NM": "",
    "TDD_CLSPRC": "70000",
    "CMPPREVDD_PRC": "-500",
    "FLUC_RT": "-0.71",
    "TDD_OPNPRC": "70500",
    "TDD_HGPRC": "71000",
    "TDD_LWPRC": "69800",
    "ACC_TRDVOL": "12345678",
    "ACC_TRDVAL": "864197460000",
    "MKTCAP": "417900000000000",
    "LIST_SHRS": "5969782550",
}
PREFERRED_ROW = {**COMMON_ROW, "ISU_CD": "005935", "ISU_NM": "삼성전자우"}

COMMON_CORP = {
    "corp_code": "00126380",
    "corp_name": "삼성전자",
    "corp_eng_name": "SAMSUNG ELECTRONICS CO,.LTD",
    "stock_code": "005930",
    "modify_date": "20260101",
}
# unlisted / not on KRX at all - must be excluded from l1b_dart_corp too.
UNLISTED_CORP = {
    "corp_code": "00434003",
    "corp_name": "다코",
    "corp_eng_name": "Daco corporation",
    "stock_code": " ",
    "modify_date": "20170630",
}

COMMON_COMPANY = {
    "corp_code": "00126380",
    "corp_name": "삼성전자",
    "corp_name_eng": "SAMSUNG ELECTRONICS CO,.LTD",
    "stock_name": "삼성전자",
    "stock_code": "005930",
    "ceo_nm": "한종희",
    "corp_cls": "Y",
    "jurir_no": "1301110006246",
    "bizr_no": "1248100998",
    "adres": "경기도 수원시 영통구 삼성로 129 (매탄동)",
    "hm_url": "www.samsung.com/sec",
    "ir_url": "",
    "phn_no": "02-2255-0114",
    "fax_no": "031-200-7538",
    "induty_code": "26410",
    "est_dt": "19690113",
    "acc_mt": "12",
}


@pytest.fixture
def l1a(tmp_path: Path):
    conn = open_layer1a(tmp_path / "db" / "layer1a.db")
    yield conn
    conn.close()


@pytest.fixture
def l1b(tmp_path: Path):
    conn = open_layer1b(tmp_path / "db" / "layer1b.db")
    yield conn
    conn.close()


def _load_krx(l1a, rows):
    load_day(
        l1a,
        market="KOSPI",
        bas_dd=DAY,
        endpoint=ENDPOINTS["KOSPI"],
        params={"basDd": "20260731"},
        rows=rows,
    )


# --- price -------------------------------------------------------------


def test_preferred_stock_excluded(l1a, l1b, tmp_path: Path) -> None:
    _load_krx(l1a, [COMMON_ROW, PREFERRED_ROW])
    load_corp_list(l1a, [COMMON_CORP], as_of=DAY)
    l1a.commit()

    written = derive_price(l1b, tmp_path / "db" / "layer1a.db")
    assert written == 1
    rows = l1b.execute("SELECT stock_code FROM l1b_krx_price_daily").fetchall()
    assert [r["stock_code"] for r in rows] == ["005930"]


def test_numeric_fields_are_cast_and_dropped_fields_are_gone(l1a, l1b, tmp_path: Path) -> None:
    _load_krx(l1a, [COMMON_ROW])
    load_corp_list(l1a, [COMMON_CORP], as_of=DAY)
    l1a.commit()

    derive_price(l1b, tmp_path / "db" / "layer1a.db")
    row = l1b.execute(
        "SELECT typeof(close_price) AS t, close_price, open_price, high_price, low_price,"
        " volume, trading_value, listed_shares, trade_date, mkt_nm, sect_tp_nm, isu_nm"
        " FROM l1b_krx_price_daily"
    ).fetchone()
    assert row["t"] == "integer"
    assert row["close_price"] == 70000
    assert row["open_price"] == 70500
    assert row["high_price"] == 71000
    assert row["low_price"] == 69800
    assert row["volume"] == 12345678
    assert row["trading_value"] == 864197460000
    assert row["listed_shares"] == 5969782550
    assert row["trade_date"] == "2026-07-31"
    assert row["mkt_nm"] == "KOSPI"
    assert row["sect_tp_nm"] == ""
    assert row["isu_nm"] == "삼성전자"

    columns = {r[1] for r in l1b.execute("PRAGMA table_info(l1b_krx_price_daily)")}
    assert "mktcap" not in columns
    assert "cmpprevdd_prc" not in columns
    assert "fluc_rt" not in columns


def test_derive_price_is_idempotent(l1a, l1b, tmp_path: Path) -> None:
    _load_krx(l1a, [COMMON_ROW, PREFERRED_ROW])
    load_corp_list(l1a, [COMMON_CORP], as_of=DAY)
    l1a.commit()

    first = derive_price(l1b, tmp_path / "db" / "layer1a.db")
    second = derive_price(l1b, tmp_path / "db" / "layer1a.db")
    assert first == second == 1
    assert l1b.execute("SELECT COUNT(*) FROM l1b_krx_price_daily").fetchone()[0] == 1


def test_derive_price_refreshes_changed_values(l1a, l1b, tmp_path: Path) -> None:
    _load_krx(l1a, [COMMON_ROW])
    load_corp_list(l1a, [COMMON_CORP], as_of=DAY)
    l1a.commit()
    derive_price(l1b, tmp_path / "db" / "layer1a.db")

    l1a.execute("UPDATE krx_daily_quote SET tdd_clsprc = '71111' WHERE isu_cd = '005930'")
    l1a.commit()
    derive_price(l1b, tmp_path / "db" / "layer1a.db")
    row = l1b.execute("SELECT close_price FROM l1b_krx_price_daily").fetchone()
    assert row["close_price"] == 71111


# --- corp ----------------------------------------------------------------


def test_only_krx_listed_corps_are_kept(l1a, l1b, tmp_path: Path) -> None:
    _load_krx(l1a, [COMMON_ROW])
    load_corp_list(l1a, [COMMON_CORP, UNLISTED_CORP], as_of=DAY)
    load_company(
        l1a,
        COMMON_COMPANY["corp_code"],
        COMMON_COMPANY,
        as_of=DAY,
        api_status="000",
        api_message="정상",
    )
    l1a.commit()

    written = derive_corporation(l1b, tmp_path / "db" / "layer1a.db")
    assert written == 1
    row = l1b.execute(
        "SELECT corp_code, stock_code, fiscal_month, induty_code FROM l1b_dart_corp"
    ).fetchone()
    assert row["corp_code"] == "00126380"
    assert row["stock_code"] == "005930"
    assert row["fiscal_month"] == 12
    assert row["induty_code"] == "26410"


def test_fiscal_month_is_integer(l1a, l1b, tmp_path: Path) -> None:
    non_dec = {**COMMON_COMPANY, "acc_mt": "03"}
    _load_krx(l1a, [COMMON_ROW])
    load_corp_list(l1a, [COMMON_CORP], as_of=DAY)
    load_company(
        l1a, non_dec["corp_code"], non_dec, as_of=DAY, api_status="000", api_message="정상"
    )
    l1a.commit()

    derive_corporation(l1b, tmp_path / "db" / "layer1a.db")
    row = l1b.execute(
        "SELECT typeof(fiscal_month) AS t, fiscal_month FROM l1b_dart_corp"
    ).fetchone()
    assert row["t"] == "integer"
    assert row["fiscal_month"] == 3


def test_uses_latest_dart_company_fetch_not_an_earlier_one(l1a, l1b, tmp_path: Path) -> None:
    """fiscal_month and induty_code must come from the SAME latest row."""
    _load_krx(l1a, [COMMON_ROW])
    load_corp_list(l1a, [COMMON_CORP], as_of=DAY)
    stale = {**COMMON_COMPANY, "acc_mt": "03", "induty_code": "99999"}
    load_company(
        l1a, stale["corp_code"], stale, as_of=date(2026, 1, 1), api_status="000", api_message="정상"
    )
    load_company(
        l1a,
        COMMON_COMPANY["corp_code"],
        COMMON_COMPANY,
        as_of=DAY,
        api_status="000",
        api_message="정상",
    )
    l1a.commit()

    derive_corporation(l1b, tmp_path / "db" / "layer1a.db")
    row = l1b.execute("SELECT fiscal_month, induty_code FROM l1b_dart_corp").fetchone()
    assert row["fiscal_month"] == 12
    assert row["induty_code"] == "26410"


def test_derive_corporation_is_idempotent(l1a, l1b, tmp_path: Path) -> None:
    _load_krx(l1a, [COMMON_ROW])
    load_corp_list(l1a, [COMMON_CORP], as_of=DAY)
    load_company(
        l1a,
        COMMON_COMPANY["corp_code"],
        COMMON_COMPANY,
        as_of=DAY,
        api_status="000",
        api_message="정상",
    )
    l1a.commit()

    first = derive_corporation(l1b, tmp_path / "db" / "layer1a.db")
    second = derive_corporation(l1b, tmp_path / "db" / "layer1a.db")
    assert first == second == 1
    assert l1b.execute("SELECT COUNT(*) FROM l1b_dart_corp").fetchone()[0] == 1


def test_rebuild_removes_corp_absent_from_newest_krx_roster_and_cascades_market_cap(
    l1a, l1b, tmp_path: Path
) -> None:
    _load_krx(l1a, [COMMON_ROW])
    load_corp_list(l1a, [COMMON_CORP], as_of=DAY)
    load_company(
        l1a,
        COMMON_COMPANY["corp_code"],
        COMMON_COMPANY,
        as_of=DAY,
        api_status="000",
        api_message="정상",
    )
    l1a.commit()
    assert derive_corporation(l1b, tmp_path / "db" / "layer1a.db") == 1
    assert derive_market_cap(l1b, tmp_path / "db" / "layer1a.db") == 1

    newer_day = date(2026, 8, 3)
    next_corp = {**COMMON_CORP, "corp_code": "00200000", "stock_code": "000020"}
    next_company = {
        **COMMON_COMPANY,
        "corp_code": "00200000",
        "stock_code": "000020",
        "corp_name": "새 상장사",
    }
    next_quote = {
        **COMMON_ROW,
        "BAS_DD": "20260803",
        "ISU_CD": "000020",
        "ISU_NM": "새 상장사",
    }
    load_day(
        l1a,
        market="KOSPI",
        bas_dd=newer_day,
        endpoint=ENDPOINTS["KOSPI"],
        params={"basDd": "20260803"},
        rows=[next_quote],
    )
    load_corp_list(l1a, [COMMON_CORP, next_corp], as_of=newer_day)
    load_company(
        l1a,
        next_company["corp_code"],
        next_company,
        as_of=newer_day,
        api_status="000",
        api_message="정상",
    )
    l1a.commit()

    assert derive_corporation(l1b, tmp_path / "db" / "layer1a.db") == 1
    assert [
        tuple(row)
        for row in l1b.execute("SELECT corp_code, stock_code FROM l1b_dart_corp ORDER BY corp_code")
    ] == [("00200000", "000020")]
    assert l1b.execute("SELECT COUNT(*) FROM l1b_krx_market_cap_daily").fetchone()[0] == 0
