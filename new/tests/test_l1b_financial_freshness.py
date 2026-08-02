"""A2 financial payload freshness gates are deterministic and no-network."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from mystock.db.derive.accounts import derive_accounts
from mystock.db.derive.filing import derive_filing
from mystock.db.ingestion.dart import raw as dart_raw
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
        "acc_mt": "12",
    }


def _row(sj_div: str, account_id: str, amount: str, receipt: str) -> dict[str, str]:
    return {
        "rcept_no": receipt,
        "reprt_code": "11011",
        "bsns_year": "2025",
        "corp_code": "c1",
        "sj_div": sj_div,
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


def _open(tmp_path: Path):
    l1a = open_layer1a(tmp_path / "a.db")
    l1b = open_layer1b(tmp_path / "b.db")
    load_company(l1a, "c1", _company(), as_of=date(2026, 1, 1), api_status="000", api_message="ok")
    l1b.execute(
        """INSERT INTO l1b_dart_fiscal_calendar
           VALUES ('c1', '2025', 12, '2025-01-01', '2025-12-31', 12,
                   'annual_report', 'r1', 12, 1)"""
    )
    return l1a, l1b


def _load(
    conn,
    rows: list[dict[str, str]],
    *,
    fs_div: str = "OFS",
    fetched_at: str = "2026-01-01T00:00:00+00:00",
    status: str = "000",
    raw_file: str | None = "raw/payload.json.gz",
) -> None:
    load_financials(
        conn,
        corp_code="c1",
        bsns_year="2025",
        reprt_code="11011",
        fs_div=fs_div,
        rows=rows,
        api_status=status,
        api_message="ok",
        fetched_at=fetched_at,
        http_status=200,
        raw_file=raw_file,
    )


def test_later_filing_correction_does_not_displace_unchanged_financial_payload(
    tmp_path: Path,
) -> None:
    l1a, l1b = _open(tmp_path)
    try:
        load_filing_page(
            l1a,
            [
                {
                    "rcept_no": "r1",
                    "corp_code": "c1",
                    "corp_name": "X",
                    "stock_code": "000001",
                    "corp_cls": "Y",
                    "report_nm": "사업보고서 (2025.12)",
                    "flr_nm": "",
                    "rcept_dt": "20260301",
                    "rm": "",
                },
                {
                    "rcept_no": "non-financial",
                    "corp_code": "c1",
                    "corp_name": "X",
                    "stock_code": "000001",
                    "corp_cls": "Y",
                    "report_nm": "[기재정정] 사업보고서 (2025.12)",
                    "flr_nm": "",
                    "rcept_dt": "20260401",
                    "rm": "",
                },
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
        _load(l1a, [_row("BS", "ifrs-full_Assets", "10", "r1")])
        l1a.commit()
        assert derive_accounts(l1b, tmp_path / "a.db") == 1
        assert l1b.execute("SELECT source_rcept_no FROM l1b_dart_fs_bs").fetchone()[0] == "r1"
        assert derive_filing(l1b, tmp_path / "a.db") == 2
    finally:
        l1a.close()
        l1b.close()


def test_newer_payload_receipt_and_same_timestamp_tie_break_by_fetch_id(tmp_path: Path) -> None:
    l1a, l1b = _open(tmp_path)
    try:
        _load(l1a, [_row("BS", "ifrs-full_Assets", "10", "old")], raw_file="raw/old.json.gz")
        _load(
            l1a,
            [_row("BS", "ifrs-full_Assets", "20", "new")],
            raw_file="raw/new.json.gz",
        )
        l1a.commit()
        assert derive_accounts(l1b, tmp_path / "a.db") == 1
        row = l1b.execute("SELECT total_assets, source_rcept_no FROM l1b_dart_fs_bs").fetchone()
        assert tuple(row) == (20, "new")
        provenance = l1b.execute(
            "SELECT raw_file, payload_rcept_no FROM l1b_dart_financial_provenance"
        ).fetchone()
        assert tuple(provenance) == ("raw/new.json.gz", "new")
    finally:
        l1a.close()
        l1b.close()


def test_identical_live_payload_is_a_later_fetch_attempt_and_wins_provenance(
    tmp_path: Path,
) -> None:
    l1a, l1b = _open(tmp_path)
    try:
        rows = [_row("BS", "ifrs-full_Assets", "10", "same")]
        body = b'{"status":"000","message":"ok","list":[{"amount":"10"}]}'
        first_path = dart_raw.financials_path(
            tmp_path / "raw", "c1", "2025", "11011", "OFS", "same", body=body
        )
        dart_raw.write_gzip(first_path, body)
        second_path = dart_raw.financials_path(
            tmp_path / "raw", "c1", "2025", "11011", "OFS", "same", body=body
        )
        dart_raw.write_gzip(second_path, body)
        assert first_path == second_path
        assert dart_raw.read_gzip(first_path) == body
        first_id, _ = load_financials(
            l1a,
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
            fs_div="OFS",
            rows=rows,
            api_status="000",
            api_message="ok",
            fetched_at="2026-01-01T00:00:00+00:00",
            http_status=200,
            raw_file=str(first_path.relative_to(tmp_path)),
            resume_existing_raw=False,
        )
        second_id, _ = load_financials(
            l1a,
            corp_code="c1",
            bsns_year="2025",
            reprt_code="11011",
            fs_div="OFS",
            rows=rows,
            api_status="000",
            api_message="ok",
            fetched_at="2026-02-01T00:00:00+00:00",
            http_status=200,
            raw_file=str(second_path.relative_to(tmp_path)),
            resume_existing_raw=False,
        )
        l1a.commit()

        assert second_id > first_id
        assert (
            l1a.execute(
                "SELECT COUNT(*) FROM fetch WHERE endpoint = 'fnlttSinglAcntAll.json'"
            ).fetchone()[0]
            == 2
        )
        assert derive_accounts(l1b, tmp_path / "a.db") == 1
        assert (
            l1b.execute("SELECT fetch_id FROM l1b_dart_financial_provenance").fetchone()[0]
            == second_id
        )
    finally:
        l1a.close()
        l1b.close()


def test_same_receipt_different_payload_is_preserved_and_quarantined(tmp_path: Path) -> None:
    l1a, l1b = _open(tmp_path)
    try:
        raw_dir = tmp_path / "raw"
        first_body = b'{"status":"000","message":"ok","list":[{"amount":"10"}]}'
        second_body = b'{"status":"000","message":"ok","list":[{"amount":"20"}]}'
        first_path = dart_raw.financials_path(
            raw_dir, "c1", "2025", "11011", "OFS", "same", body=first_body
        )
        dart_raw.write_gzip(first_path, first_body)
        second_path = dart_raw.financials_path(
            raw_dir, "c1", "2025", "11011", "OFS", "same", body=second_body
        )
        dart_raw.write_gzip(second_path, second_body)
        assert first_path != second_path
        assert dart_raw.read_gzip(first_path) == first_body
        assert dart_raw.read_gzip(second_path) == second_body

        _load(
            l1a,
            [_row("BS", "ifrs-full_Assets", "10", "same")],
            raw_file=str(first_path.relative_to(tmp_path)),
        )
        _load(
            l1a,
            [_row("BS", "ifrs-full_Assets", "20", "same")],
            fetched_at="2026-02-01T00:00:00+00:00",
            raw_file=str(second_path.relative_to(tmp_path)),
        )
        l1a.commit()

        assert derive_accounts(l1b, tmp_path / "a.db") == 0
        assert l1b.execute("SELECT COUNT(*) FROM l1b_dart_fs_bs").fetchone()[0] == 0
        assert l1b.execute("SELECT COUNT(*) FROM l1b_dart_financial_provenance").fetchone()[0] == 0
        blocked = l1b.execute(
            "SELECT fetch_id, reason_code, evidence_json "
            "FROM l1b_dart_financial_quarantine ORDER BY fetch_id"
        ).fetchall()
        assert len(blocked) == 2
        assert {row["reason_code"] for row in blocked} == {"SAME_RECEIPT_PAYLOAD_CONFLICT"}
        evidence = json.loads(blocked[0]["evidence_json"])
        assert {item["raw_file"] for item in evidence["payloads"]} == {
            str(first_path.relative_to(tmp_path)),
            str(second_path.relative_to(tmp_path)),
        }
        assert len({item["payload_sha256"] for item in evidence["payloads"]}) == 2
    finally:
        l1a.close()
        l1b.close()


def test_failed_later_attempt_does_not_displace_latest_success(tmp_path: Path) -> None:
    l1a, l1b = _open(tmp_path)
    try:
        _load(l1a, [_row("BS", "ifrs-full_Assets", "10", "good")], raw_file="raw/good.json.gz")
        _load(
            l1a,
            [],
            status="013",
            fetched_at="2026-02-01T00:00:00+00:00",
            raw_file="raw/no-data.json.gz",
        )
        l1a.commit()
        assert derive_accounts(l1b, tmp_path / "a.db") == 1
        assert l1b.execute("SELECT source_rcept_no FROM l1b_dart_fs_bs").fetchone()[0] == "good"
    finally:
        l1a.close()
        l1b.close()


def test_key_without_any_successful_payload_is_quarantined(tmp_path: Path) -> None:
    l1a, l1b = _open(tmp_path)
    try:
        _load(
            l1a,
            [],
            status="013",
            fetched_at="2026-02-01T00:00:00+00:00",
            raw_file="raw/no-data.json.gz",
        )
        l1a.commit()
        assert derive_accounts(l1b, tmp_path / "a.db") == 0
        assert (
            l1b.execute("SELECT reason_code FROM l1b_dart_financial_quarantine").fetchone()[0]
            == "NO_SUCCESSFUL_PAYLOAD"
        )
    finally:
        l1a.close()
        l1b.close()


def test_latest_success_zero_row_payload_blocks_without_fallback(tmp_path: Path) -> None:
    l1a, l1b = _open(tmp_path)
    try:
        _load(l1a, [_row("BS", "ifrs-full_Assets", "10", "old")], raw_file="raw/old.json.gz")
        _load(l1a, [], fetched_at="2026-02-01T00:00:00+00:00", raw_file="raw/empty.json.gz")
        l1a.commit()
        assert derive_accounts(l1b, tmp_path / "a.db") == 0
        assert (
            l1b.execute("SELECT reason_code FROM l1b_dart_financial_quarantine").fetchone()[0]
            == "EMPTY_SUCCESS_PAYLOAD"
        )
    finally:
        l1a.close()
        l1b.close()


@pytest.mark.parametrize("raw_file", [None, ""])
def test_latest_success_missing_raw_provenance_blocks_without_fallback(
    tmp_path: Path, raw_file: str | None
) -> None:
    l1a, l1b = _open(tmp_path)
    try:
        _load(l1a, [_row("BS", "ifrs-full_Assets", "10", "old")], raw_file="raw/old.json.gz")
        _load(
            l1a,
            [_row("BS", "ifrs-full_Assets", "20", "latest")],
            fetched_at="2026-02-01T00:00:00+00:00",
            raw_file=raw_file,
        )
        l1a.commit()
        assert derive_accounts(l1b, tmp_path / "a.db") == 0
        assert (
            l1b.execute("SELECT reason_code FROM l1b_dart_financial_quarantine").fetchone()[0]
            == "RAW_PROVENANCE_MISSING"
        )
    finally:
        l1a.close()
        l1b.close()


def test_latest_success_row_count_mismatch_blocks_without_fallback(tmp_path: Path) -> None:
    l1a, l1b = _open(tmp_path)
    try:
        _load(l1a, [_row("BS", "ifrs-full_Assets", "10", "old")], raw_file="raw/old.json.gz")
        _load(
            l1a,
            [_row("BS", "ifrs-full_Assets", "20", "latest")],
            fetched_at="2026-02-01T00:00:00+00:00",
            raw_file="raw/latest.json.gz",
        )
        l1a.execute("UPDATE fetch SET row_count = 2 WHERE raw_file = 'raw/latest.json.gz'")
        l1a.commit()
        assert derive_accounts(l1b, tmp_path / "a.db") == 0
        assert (
            l1b.execute("SELECT reason_code FROM l1b_dart_financial_quarantine").fetchone()[0]
            == "INCOMPLETE_PAYLOAD"
        )
    finally:
        l1a.close()
        l1b.close()


def test_intra_statement_mixed_receipts_are_quarantined(tmp_path: Path) -> None:
    l1a, l1b = _open(tmp_path)
    try:
        _load(
            l1a,
            [
                _row("BS", "ifrs-full_Assets", "10", "r1"),
                _row("BS", "ifrs-full_Liabilities", "20", "r2"),
            ],
            raw_file="raw/mixed.json.gz",
        )
        l1a.commit()
        assert derive_accounts(l1b, tmp_path / "a.db") == 0
        assert (
            l1b.execute("SELECT reason_code FROM l1b_dart_financial_quarantine").fetchone()[0]
            == "MIXED_PAYLOAD_RECEIPTS"
        )
    finally:
        l1a.close()
        l1b.close()


def test_cross_statement_receipt_mismatch_is_quarantined(tmp_path: Path) -> None:
    l1a, l1b = _open(tmp_path)
    try:
        _load(
            l1a,
            [
                _row("BS", "ifrs-full_Assets", "10", "bs-receipt"),
                _row("IS", "ifrs-full_Revenue", "20", "is-receipt"),
                _row("CF", "ifrs-full_CashFlowsFromUsedInOperatingActivities", "30", "cf-receipt"),
            ],
            raw_file="raw/cross-statement.json.gz",
        )
        l1a.commit()
        assert derive_accounts(l1b, tmp_path / "a.db") == 0
        blocked = l1b.execute(
            "SELECT reason_code, evidence_json FROM l1b_dart_financial_quarantine"
        ).fetchone()
        assert blocked["reason_code"] == "CROSS_STATEMENT_RECEIPT_MISMATCH"
        assert json.loads(blocked["evidence_json"])["statement_receipts"] == {
            "BS": ["bs-receipt"],
            "CF": ["cf-receipt"],
            "IS": ["is-receipt"],
        }
    finally:
        l1a.close()
        l1b.close()


def test_cfs_wins_as_a_report_and_parent_income_contract_is_exact(tmp_path: Path) -> None:
    l1a, l1b = _open(tmp_path)
    try:
        _load(
            l1a,
            [
                _row("BS", "ifrs-full_Assets", "100", "cfs"),
                _row("IS", "ifrs-full_ProfitLoss", "30", "cfs"),
                _row("IS", "ifrs-full_ProfitLossAttributableToOwnersOfParent", "20", "cfs"),
                _row("CF", "ifrs-full_CashFlowsFromUsedInOperatingActivities", "5", "cfs"),
            ],
            fs_div="CFS",
            raw_file="raw/cfs.json.gz",
        )
        _load(
            l1a,
            [
                _row("BS", "ifrs-full_Assets", "999", "ofs"),
                _row("IS", "ifrs-full_ProfitLoss", "40", "ofs"),
            ],
            fs_div="OFS",
            raw_file="raw/ofs.json.gz",
        )
        l1a.commit()
        assert derive_accounts(l1b, tmp_path / "a.db") == 3
        row = l1b.execute(
            "SELECT fs_div, net_income, net_income_parent, source_rcept_no FROM l1b_dart_fs_is"
        ).fetchone()
        assert tuple(row) == ("CFS", 30, 20, "cfs")
    finally:
        l1a.close()
        l1b.close()


def test_ofs_parent_income_uses_profit_loss_and_filing_uses_calendar(tmp_path: Path) -> None:
    l1a, l1b = _open(tmp_path)
    try:
        filing = {
            "rcept_no": "ofs",
            "corp_code": "c1",
            "corp_name": "X",
            "stock_code": "000001",
            "corp_cls": "Y",
            "report_nm": "사업보고서 (2025.12)",
            "flr_nm": "",
            "rcept_dt": "20260301",
            "rm": "",
        }
        load_filing_page(
            l1a,
            [filing],
            bgn_de="20260101",
            end_de="20261231",
            page_no=1,
            page_count=100,
            corp_code=None,
            last_reprt_at=None,
            api_status="000",
            api_message="ok",
        )
        _load(l1a, [_row("IS", "ifrs-full_ProfitLoss", "40", "ofs")], raw_file="raw/ofs.json.gz")
        l1a.commit()
        assert derive_accounts(l1b, tmp_path / "a.db") == 1
        assert l1b.execute("SELECT net_income_parent FROM l1b_dart_fs_is").fetchone()[0] == 40
        assert derive_filing(l1b, tmp_path / "a.db") == 1
    finally:
        l1a.close()
        l1b.close()
