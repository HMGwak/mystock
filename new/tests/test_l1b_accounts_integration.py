from datetime import date
from pathlib import Path

import pytest

from mystock.db.derive.accounts import derive_accounts
from mystock.db.derive.filing import derive_filing
from mystock.db.ingestion.dart.load import load_company, load_filing_page, load_financials
from mystock.db.storage.connection import open_layer1a, open_layer1b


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
    l1b.execute("INSERT INTO l1b_dart_corp VALUES ('c1','000001','X','Y',12,'010')")
    l1b.execute(
        """INSERT INTO l1b_dart_fiscal_calendar
           VALUES ('c1', '2025', 12, '2025-01-01', '2025-12-31', 12,
                   'annual_report', 'r1', 12, 1)"""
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
    assert l1b.execute("SELECT total_assets FROM l1b_dart_fs_bs").fetchone()[0] == 100
    assert derive_filing(l1b, tmp_path / "a.db") == 2
    assert derive_accounts(l1b, tmp_path / "a.db") == 3
    assert l1b.execute("SELECT total_assets FROM l1b_dart_fs_bs").fetchone()[0] == 100
    assert l1b.execute("SELECT trade_receivables FROM l1b_dart_fs_bs").fetchone()[0] == 11
    assert l1b.execute("SELECT revenue FROM l1b_dart_fs_is").fetchone()[0] == 200
    provenance = l1b.execute(
        "SELECT fetch_id, raw_file, payload_rcept_no, api_status FROM l1b_dart_financial_provenance"
    ).fetchone()
    assert tuple(provenance[1:]) == ("raw/cfs-r1.json.gz", "r1", "000")
    assert derive_accounts(l1b, tmp_path / "a.db") == 3
    assert (
        l1b.execute("SELECT value FROM meta_l1b WHERE key='account_map_version'").fetchone()[0]
        == "2"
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
        l1b.execute("SELECT reason_code FROM l1b_dart_financial_quarantine").fetchone()[0]
        == "INCOMPLETE_PAYLOAD"
    )
    l1a.execute("UPDATE dart_financial_row SET rcept_no='r1'")
    l1a.commit()
    l1b.execute("DELETE FROM l1b_dart_fiscal_calendar")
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
        l1b.execute("SELECT reason_code FROM l1b_dart_financial_quarantine").fetchone()[0]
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
    assert l1b.execute("SELECT total_assets FROM l1b_dart_fs_bs").fetchone()[0] == 77
    l1a.close()
    l1b.close()
