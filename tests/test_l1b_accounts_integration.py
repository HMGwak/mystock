from datetime import date
from pathlib import Path

import pytest

from mystock.l1a.dart.load import load_company, load_filing_page, load_financials
from mystock.l1b.accounts import derive_accounts
from mystock.l1b.filing import derive_filing
from mystock.manage.connection import open_layer1a, open_layer1b


def _company() -> dict[str, str]:
    return {
        "corp_code": "c1",
        "corp_name": "X",
        "corp_name_eng": "X",
        "stock_name": "X",
        "stock_code": "000001",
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
        "acc_mt": "03",
    }


def _row(sj: str, account_id: str, amount: str, receipt: str = "r1") -> dict[str, str]:
    return {
        "rcept_no": receipt,
        "reprt_code": "11011",
        "bsns_year": "2025",
        "corp_code": "c1",
        "sj_div": sj,
        "sj_nm": "",
        "account_id": account_id,
        "account_nm": "",
        "account_detail": "",
        "thstrm_nm": "",
        "thstrm_amount": amount,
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


def _setup(tmp_path: Path):
    l1a = open_layer1a(tmp_path / "a.db")
    l1b = open_layer1b(tmp_path / "b.db")
    load_company(l1a, "c1", _company(), as_of=date(2026, 1, 1), api_status="000", api_message="ok")
    l1b.execute("INSERT INTO corp VALUES ('c1','000001','X','Y',12,'010')")
    l1b.execute(
        """INSERT INTO fiscal_period VALUES
           ('c1', '2025-12-31', '11011', '2025', '2025-01-01', 12,
            2025, 4, '2025-12-31', 0, 'resolved', 'annual_report', '{}')"""
    )
    return l1a, l1b


def test_accounts_cfs_choice_priority_metadata_and_idempotency(tmp_path: Path) -> None:
    l1a, l1b = _setup(tmp_path)
    filing = {
        "rcept_no": "r1",
        "corp_code": "c1",
        "corp_name": "X",
        "stock_code": "000001",
        "corp_cls": "Y",
        "report_nm": "사업보고서 (2025.12)",
        "flr_nm": "",
        "rcept_dt": "20260331",
        "rm": "",
    }
    correction = {
        **filing,
        "rcept_no": "r2",
        "report_nm": "[기재정정]사업보고서 (2025.12)",
        "rcept_dt": "20260331",
    }
    load_filing_page(
        l1a,
        [filing, correction],
        bgn_de="20260101",
        end_de="20261231",
        page_no=1,
        page_count=100,
        corp_code=None,
        last_reprt_at=None,
        api_status="000",
        api_message="ok",
    )
    cfs = [
        _row("BS", "ifrs-full_Assets", "100"),
        _row("IS", "ifrs-full_Revenue", "200"),
        _row("CF", "ifrs-full_CashFlowsFromUsedInOperatingActivities", "30"),
        _row("BS", "dart_ShortTermTradeReceivable", "11"),
        _row("BS", "ifrs-full_CurrentTradeReceivables", "22"),
    ]
    ofs = [
        _row("BS", "ifrs-full_Assets", "999", "o1"),
        _row("IS", "ifrs-full_Revenue", "999", "o1"),
    ]
    load_financials(
        l1a,
        corp_code="c1",
        bsns_year="2025",
        reprt_code="11011",
        fs_div="CFS",
        rows=cfs,
        api_status="000",
        api_message="ok",
        raw_file="raw/cfs-r1.json.gz",
    )
    load_financials(
        l1a,
        corp_code="c1",
        bsns_year="2025",
        reprt_code="11011",
        fs_div="OFS",
        rows=ofs,
        api_status="000",
        api_message="ok",
        raw_file="raw/ofs-o1.json.gz",
    )
    l1a.commit()
    assert derive_accounts(l1b, tmp_path / "a.db") == 3
    assert l1b.execute("SELECT total_assets FROM fs_bs").fetchone()[0] == 100
    assert derive_filing(l1b, tmp_path / "a.db") == 2
    assert derive_accounts(l1b, tmp_path / "a.db") == 3
    assert l1b.execute("SELECT total_assets FROM fs_bs").fetchone()[0] == 100
    assert l1b.execute("SELECT trade_receivables FROM fs_bs").fetchone()[0] == 11
    assert l1b.execute("SELECT revenue FROM fs_is").fetchone()[0] == 200
    provenance = l1b.execute(
        "SELECT fetch_id, raw_file, payload_rcept_no, api_status FROM financial_provenance"
    ).fetchone()
    assert tuple(provenance[1:]) == ("raw/cfs-r1.json.gz", "r1", "000")
    assert derive_accounts(l1b, tmp_path / "a.db") == 3
    assert (
        l1b.execute("SELECT value FROM meta WHERE key='account_map_version'").fetchone()[0]
        == "5"
    )
    l1a.close()
    l1b.close()


@pytest.mark.parametrize("bad_amount", ["1.5", "not-a-number"])
def test_invalid_amounts_raise(tmp_path: Path, bad_amount: str) -> None:
    l1a, l1b = _setup(tmp_path)
    load_financials(
        l1a,
        corp_code="c1",
        bsns_year="2025",
        reprt_code="11011",
        fs_div="CFS",
        rows=[_row("BS", "ifrs-full_Assets", bad_amount)],
        api_status="000",
        api_message="ok",
        raw_file="raw/bad.json.gz",
    )
    l1a.commit()
    with pytest.raises(ValueError, match="amount"):
        derive_accounts(l1b, tmp_path / "a.db")


def test_missing_source_receipt_is_quarantined_and_calendar_is_required(tmp_path: Path) -> None:
    l1a, l1b = _setup(tmp_path)
    load_financials(
        l1a,
        corp_code="c1",
        bsns_year="2025",
        reprt_code="11011",
        fs_div="CFS",
        rows=[_row("BS", "ifrs-full_Assets", "1", "")],
        api_status="000",
        api_message="ok",
        raw_file="raw/missing-receipt.json.gz",
    )
    l1a.commit()
    assert derive_accounts(l1b, tmp_path / "a.db") == 0
    assert (
        l1b.execute("SELECT reason_code FROM financial_quarantine").fetchone()[0]
        == "INCOMPLETE_PAYLOAD"
    )
    l1a.execute("UPDATE dart_financial_row SET rcept_no='r1'")
    l1a.commit()
    l1b.execute("DELETE FROM fiscal_period")
    assert derive_accounts(l1b, tmp_path / "a.db") == 0
    l1a.close()
    l1b.close()


def test_conflicting_source_receipts_are_quarantined(tmp_path: Path) -> None:
    l1a, l1b = _setup(tmp_path)
    load_financials(
        l1a,
        corp_code="c1",
        bsns_year="2025",
        reprt_code="11011",
        fs_div="CFS",
        rows=[
            _row("BS", "ifrs-full_Assets", "1", "r1"),
            _row("BS", "ifrs-full_Liabilities", "2", "r2"),
        ],
        api_status="000",
        api_message="ok",
        raw_file="raw/mixed-receipt.json.gz",
    )
    l1a.commit()
    assert derive_accounts(l1b, tmp_path / "a.db") == 0
    assert (
        l1b.execute("SELECT reason_code FROM financial_quarantine").fetchone()[0]
        == "MIXED_PAYLOAD_RECEIPTS"
    )
    l1a.close()
    l1b.close()


def test_mixed_currency_raises(tmp_path: Path) -> None:
    l1a, l1b = _setup(tmp_path)
    first = _row("BS", "ifrs-full_Assets", "1")
    second = {**_row("BS", "ifrs-full_Liabilities", "2"), "currency": "USD"}
    load_financials(
        l1a,
        corp_code="c1",
        bsns_year="2025",
        reprt_code="11011",
        fs_div="CFS",
        rows=[first, second],
        api_status="000",
        api_message="ok",
        raw_file="raw/currency.json.gz",
    )
    l1a.commit()
    with pytest.raises(ValueError, match="currencies"):
        derive_accounts(l1b, tmp_path / "a.db")
    l1a.close()
    l1b.close()


def test_ofs_is_used_only_when_cfs_is_absent(tmp_path: Path) -> None:
    l1a, l1b = _setup(tmp_path)
    load_financials(
        l1a,
        corp_code="c1",
        bsns_year="2025",
        reprt_code="11011",
        fs_div="OFS",
        rows=[_row("BS", "ifrs-full_Assets", "77", "o1")],
        api_status="000",
        api_message="ok",
        raw_file="raw/only-ofs.json.gz",
    )
    l1a.commit()
    assert derive_accounts(l1b, tmp_path / "a.db") == 1
    assert l1b.execute("SELECT total_assets FROM fs_bs").fetchone()[0] == 77
    l1a.close()
    l1b.close()


def test_report_grain_temporal_semantics_and_missing_period_quarantine(tmp_path: Path) -> None:
    l1a, l1b = _setup(tmp_path)
    l1b.execute(
        """INSERT INTO fiscal_period VALUES
           ('c1', '2025-09-30', '11014', '2025', '2025-01-01', 9,
            2025, 3, '2025-12-31', 0, 'resolved', 'annual_report', '{}')"""
    )
    quarter_rows = [
        {**_row("BS", "ifrs-full_Assets", "100", "q3"), "reprt_code": "11014"},
        {**_row("IS", "ifrs-full_Revenue", "30", "q3"), "reprt_code": "11014"},
        {
            **_row("CF", "ifrs-full_CashFlowsFromUsedInOperatingActivities", "9", "q3"),
            "reprt_code": "11014",
        },
    ]
    load_financials(
        l1a,
        corp_code="c1",
        bsns_year="2025",
        reprt_code="11014",
        fs_div="CFS",
        rows=quarter_rows,
        api_status="000",
        api_message="ok",
        raw_file="raw/q3.json.gz",
    )
    malformed = {**_row("BS", "ifrs-full_Assets", "1", "bad"), "bsns_year": "2024"}
    load_financials(
        l1a,
        corp_code="c1",
        bsns_year="2024",
        reprt_code="11011",
        fs_div="OFS",
        rows=[malformed],
        api_status="000",
        api_message="ok",
        raw_file="raw/missing-period.json.gz",
    )
    l1a.commit()

    assert derive_accounts(l1b, tmp_path / "a.db") == 3
    assert tuple(l1b.execute("SELECT period_end FROM fs_bs").fetchone()) == ("2025-09-30",)
    assert tuple(
        l1b.execute("SELECT period_start, period_months FROM fs_is").fetchone()
    ) == ("2025-07-01", 3)
    assert tuple(
        l1b.execute("SELECT period_start, period_months FROM fs_cf").fetchone()
    ) == ("2025-01-01", 9)
    assert tuple(
        l1b.execute(
            "SELECT period_end, reprt_code, fs_div FROM financial_provenance"
        ).fetchone()
    ) == ("2025-09-30", "11014", "CFS")
    assert tuple(
        l1b.execute(
            "SELECT period_end, reason_code FROM financial_quarantine "
            "WHERE dart_bsns_year='2024'"
        ).fetchone()
    ) == (None, "FISCAL_PERIOD_NOT_FOUND")
    l1a.close()
    l1b.close()


def test_nonstandard_account_id_maps_by_exact_korean_name(tmp_path: Path) -> None:
    l1a, l1b = _setup(tmp_path)
    row = {
        **_row("IS", "-표준계정코드 미사용-", "123"),
        "account_nm": "금융비용",
    }
    load_financials(
        l1a,
        corp_code="c1",
        bsns_year="2025",
        reprt_code="11011",
        fs_div="CFS",
        rows=[row],
        api_status="000",
        api_message="ok",
        raw_file="raw/name-fallback.json.gz",
    )
    l1a.commit()

    assert derive_accounts(l1b, tmp_path / "a.db") == 1
    assert l1b.execute("SELECT finance_costs FROM fs_is").fetchone()[0] == 123
    l1a.close()
    l1b.close()


def test_standard_account_id_beats_name_fallback(tmp_path: Path) -> None:
    l1a, l1b = _setup(tmp_path)
    rows = [
        {**_row("IS", "ifrs-full_FinanceCosts", "200"), "account_nm": "금융비용"},
        {**_row("IS", "-표준계정코드 미사용-", "999"), "account_nm": "금융비용"},
    ]
    load_financials(
        l1a,
        corp_code="c1",
        bsns_year="2025",
        reprt_code="11011",
        fs_div="CFS",
        rows=rows,
        api_status="000",
        api_message="ok",
        raw_file="raw/standard-wins.json.gz",
    )
    l1a.commit()

    assert derive_accounts(l1b, tmp_path / "a.db") == 1
    assert l1b.execute("SELECT finance_costs FROM fs_is").fetchone()[0] == 200
    assert l1b.execute("SELECT mapping_conflicts_json FROM fs_is").fetchone()[0] is None
    l1a.close()
    l1b.close()


def test_name_fallback_conflict_records_conflict_and_leaves_column_null(
    tmp_path: Path,
) -> None:
    l1a, l1b = _setup(tmp_path)
    rows = [
        {**_row("IS", "-표준계정코드 미사용-", "300"), "account_nm": "금융비용"},
        {**_row("IS", "-표준계정코드 미사용-", "400"), "account_nm": "금융비용"},
    ]
    load_financials(
        l1a,
        corp_code="c1",
        bsns_year="2025",
        reprt_code="11011",
        fs_div="CFS",
        rows=rows,
        api_status="000",
        api_message="ok",
        raw_file="raw/name-fallback-conflict.json.gz",
    )
    l1a.commit()

    assert derive_accounts(l1b, tmp_path / "a.db") == 1
    finance_costs, conflicts_json = l1b.execute(
        "SELECT finance_costs, mapping_conflicts_json FROM fs_is"
    ).fetchone()
    assert finance_costs is None
    assert conflicts_json is not None
    assert "finance_costs" in conflicts_json
    assert "300" in conflicts_json
    assert "400" in conflicts_json
    l1a.close()
    l1b.close()
