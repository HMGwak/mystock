"""Company market-cap derivation includes preferred issues and blocks bad links."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from mystock.db.derive.market_cap import derive_market_cap
from mystock.db.ingestion.krx.client import ENDPOINTS
from mystock.db.ingestion.krx.load import load_day
from mystock.db.storage.connection import open_layer1a, open_layer1b


def _quote(code: str, cap: str, *, day: str = "20260731") -> dict[str, str]:
    return {
        "BAS_DD": day,
        "ISU_CD": code,
        "ISU_NM": code,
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
        "MKTCAP": cap,
        "LIST_SHRS": "1",
    }


def _open(tmp_path: Path):
    l1a = open_layer1a(tmp_path / "a.db")
    l1b = open_layer1b(tmp_path / "b.db")
    l1b.execute("INSERT INTO l1b_dart_corp VALUES ('c1', '005930', 'X', 'Y', 12, '010')")
    return l1a, l1b


def _load_day(conn, rows: list[dict[str, str]], bas_dd: str = "20260731") -> None:
    load_day(
        conn,
        market="KOSPI",
        bas_dd=date.fromisoformat(f"{bas_dd[:4]}-{bas_dd[4:6]}-{bas_dd[6:8]}"),
        endpoint=ENDPOINTS["KOSPI"],
        params={"basDd": bas_dd},
        rows=rows,
    )


def test_total_market_cap_sums_zero_one_and_multiple_preferred_issues(tmp_path: Path) -> None:
    l1a, l1b = _open(tmp_path)
    try:
        _load_day(l1a, [_quote("005930", "100"), _quote("005935", "10"), _quote("005931", "1")])
        l1a.commit()
        assert derive_market_cap(l1b, tmp_path / "a.db") == 1
        row = l1b.execute(
            "SELECT common_market_cap, preferred_market_cap, total_market_cap, "
            "preferred_issue_count "
            "FROM l1b_krx_market_cap_daily"
        ).fetchone()
        assert tuple(row) == (100, 11, 111, 2)
    finally:
        l1a.close()
        l1b.close()


def test_missing_preferred_quote_propagates_null_total(tmp_path: Path) -> None:
    l1a, l1b = _open(tmp_path)
    try:
        _load_day(l1a, [_quote("005930", "100"), _quote("005935", "10")])
        _load_day(
            l1a,
            [_quote("005930", "101", day="20260801"), _quote("005935", "", day="20260801")],
            "20260801",
        )
        l1a.commit()
        derive_market_cap(l1b, tmp_path / "a.db")
        rows = l1b.execute(
            "SELECT trade_date, preferred_market_cap, total_market_cap "
            "FROM l1b_krx_market_cap_daily ORDER BY trade_date"
        ).fetchall()
        assert [tuple(row) for row in rows] == [
            ("2026-07-31", 10, 110),
            ("2026-08-01", None, None),
        ]
    finally:
        l1a.close()
        l1b.close()


def test_no_preferred_issue_keeps_common_market_cap_as_total(tmp_path: Path) -> None:
    l1a, l1b = _open(tmp_path)
    try:
        _load_day(l1a, [_quote("005930", "100")])
        l1a.commit()
        assert derive_market_cap(l1b, tmp_path / "a.db") == 1
        row = l1b.execute(
            "SELECT preferred_market_cap, total_market_cap, preferred_issue_count "
            "FROM l1b_krx_market_cap_daily"
        ).fetchone()
        assert tuple(row) == (0, 100, 0)
    finally:
        l1a.close()
        l1b.close()


def test_latest_day_contract_ignores_historical_delisted_orphan(tmp_path: Path) -> None:
    l1a, l1b = _open(tmp_path)
    try:
        _load_day(l1a, [_quote("005930", "100"), _quote("005935", "10")])
        _load_day(
            l1a,
            [_quote("005930", "90", day="20260730"), _quote("123456", "1", day="20260730")],
            "20260730",
        )
        l1a.commit()

        assert derive_market_cap(l1b, tmp_path / "a.db") == 2
        rows = l1b.execute(
            "SELECT trade_date, total_market_cap FROM l1b_krx_market_cap_daily ORDER BY trade_date"
        ).fetchall()
        assert [tuple(row) for row in rows] == [
            ("2026-07-30", 90),
            ("2026-07-31", 110),
        ]
    finally:
        l1a.close()
        l1b.close()


@pytest.mark.parametrize("kind", ["bad_common", "duplicate_prefix", "orphan"])
def test_stock_code_link_contract_fails_closed(tmp_path: Path, kind: str) -> None:
    l1a, l1b = _open(tmp_path)
    try:
        rows = [_quote("005930", "100")]
        if kind == "bad_common":
            l1b.execute("UPDATE l1b_dart_corp SET stock_code = '005931'")
            rows = [_quote("005931", "100")]
        elif kind == "duplicate_prefix":
            l1b.execute("INSERT INTO l1b_dart_corp VALUES ('c2', '005931', 'Y', 'Y', 12, '010')")
            rows.append(_quote("005931", "1"))
        else:
            rows.append(_quote("123456", "1"))
        _load_day(l1a, rows)
        l1a.commit()
        with pytest.raises(RuntimeError, match="stock-code link contract"):
            derive_market_cap(l1b, tmp_path / "a.db")
    finally:
        l1a.close()
        l1b.close()
