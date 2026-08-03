"""Read-only consistency checks between DART filings and financial rows.

The checks intentionally operate on the L1a tables and return deterministic
tuples.  They do not update either the database or the append-only raw store.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass

from mystock.domain.periodic_report_identity import (
    ReportIdentity,
    normalize_report_name,
    parse_report_suffix,
    resolve_identity,
)


@dataclass(frozen=True)
class FinancialIdentity:
    """One distinct financial-statement receipt represented in L1a."""

    rcept_no: str
    corp_code: str | None
    bsns_year: str | None
    reprt_code: str | None


@dataclass(frozen=True)
class MissingFinancialFiling:
    """A financial receipt that has no matching ``dart_filing`` row."""

    rcept_no: str
    corp_code: str | None
    bsns_year: str | None
    reprt_code: str | None


@dataclass(frozen=True, order=True)
class RegularFilingDiagnostic:
    """Why a periodic filing is not represented by a finance API receipt."""

    rcept_no: str
    corp_code: str
    bsns_year: str
    reprt_code: str
    report_nm: str
    is_correction: bool
    listed_backfill_eligible: bool
    alternate_financial_rcept_no: str | None = None

    @property
    def correction_status(self) -> str:
        return "correction" if self.is_correction else "original"

    @property
    def has_alternate_receipt(self) -> bool:
        return self.alternate_financial_rcept_no is not None


@dataclass(frozen=True)
class ReconciliationResult:
    year: str
    financial_identities: tuple[FinancialIdentity, ...]
    missing_finance_filings: tuple[MissingFinancialFiling, ...]
    missing_regular_finance: tuple[RegularFilingDiagnostic, ...]
    missing_finance_sample: tuple[MissingFinancialFiling, ...] = ()
    regular_missing_sample: tuple[RegularFilingDiagnostic, ...] = ()

    @property
    def financial_count(self) -> int:
        return len(self.financial_identities)

    @property
    def missing_finance_filings_count(self) -> int:
        return len(self.missing_finance_filings)

    @property
    def missing_count(self) -> int:
        """Short alias used by CLI/tests for the finance -> filing check."""
        return self.missing_finance_filings_count

    @property
    def regular_missing_count(self) -> int:
        return len(self.missing_regular_finance)

    @property
    def missing_finance_rcept_nos(self) -> tuple[str, ...]:
        return tuple(item.rcept_no for item in self.missing_finance_filings)

    @property
    def missing_finance_samples(self) -> tuple[MissingFinancialFiling, ...]:
        return self.missing_finance_sample

    @property
    def regular_missing_samples(self) -> tuple[RegularFilingDiagnostic, ...]:
        return self.regular_missing_sample


@dataclass(frozen=True, order=True)
class FinancialFreshnessFinding:
    """A selected financial payload that cannot safely produce L1b facts."""

    corp_code: str
    bsns_year: str
    reprt_code: str
    fs_div: str
    fetch_id: int
    reason_code: str


def financial_freshness_audit(
    conn: sqlite3.Connection, year: str
) -> tuple[FinancialFreshnessFinding, ...]:
    """Audit payload freshness without treating filing-list corrections as data.

    The newest *successful* response per request key wins by fetched_at then
    fetch ID. Failed attempts never displace a previous successful payload.
    A selected payload must retain raw provenance, rows, one receipt, and the
    identity that was requested; otherwise the finding is a safe refetch
    candidate rather than permission to use an older payload.
    """
    selected: dict[tuple[str, str, str, str], sqlite3.Row] = {}
    rows = conn.execute(
        """
        SELECT id, params_json, fetched_at, raw_file, http_status, api_status, row_count
        FROM fetch
        WHERE source = 'dart' AND endpoint = 'fnlttSinglAcntAll.json'
          AND api_status = '000' AND (http_status IS NULL OR http_status = 200)
        ORDER BY fetched_at DESC, id DESC
        """
    ).fetchall()
    for row in rows:
        try:
            params = json.loads(row["params_json"])
            key = (
                str(params["corp_code"]),
                str(params["bsns_year"]),
                str(params["reprt_code"]),
                str(params["fs_div"]),
            )
        except (TypeError, KeyError, json.JSONDecodeError):
            continue
        if key[1] == year and key[3] in {"CFS", "OFS"}:
            selected.setdefault(key, row)
    findings: list[FinancialFreshnessFinding] = []
    for (corp_code, bsns_year, reprt_code, fs_div), fetch in selected.items():
        source_rows = conn.execute(
            "SELECT rcept_no, corp_code, bsns_year, reprt_code, fs_div, sj_div"
            " FROM dart_financial_row WHERE fetch_id = ? ORDER BY response_pos",
            (fetch["id"],),
        ).fetchall()
        reason: str | None = None
        if not fetch["raw_file"] or not str(fetch["raw_file"]).strip():
            reason = "RAW_PROVENANCE_MISSING"
        elif not source_rows:
            reason = "EMPTY_SUCCESS_PAYLOAD"
        elif int(fetch["row_count"]) != len(source_rows):
            reason = "INCOMPLETE_PAYLOAD"
        else:
            receipts = {str(row["rcept_no"]).strip() for row in source_rows if row["rcept_no"]}
            missing_receipt = any(not row["rcept_no"] for row in source_rows)
            if not receipts or len(receipts) != 1 or missing_receipt:
                reason = "MIXED_PAYLOAD_RECEIPTS" if len(receipts) > 1 else "INCOMPLETE_PAYLOAD"
            elif any(
                row["corp_code"] != corp_code
                or row["bsns_year"] != bsns_year
                or row["reprt_code"] != reprt_code
                or row["fs_div"] != fs_div
                for row in source_rows
            ):
                reason = "INCOMPLETE_PAYLOAD"
            elif not any(row["sj_div"] in {"BS", "IS", "CIS", "CF"} for row in source_rows):
                reason = "INCOMPLETE_PAYLOAD"
        if reason is not None:
            findings.append(
                FinancialFreshnessFinding(
                    corp_code, bsns_year, reprt_code, fs_div, int(fetch["id"]), reason
                )
            )
    return tuple(sorted(findings))


def dedupe_financial_rows(
    conn: sqlite3.Connection, *, year: str | None = None
) -> tuple[FinancialIdentity, ...]:
    """Dedupe account rows by (receipt, corporation, year, report code)."""
    if year is None:
        rows = conn.execute(
            "SELECT DISTINCT rcept_no, corp_code, bsns_year, reprt_code"
            " FROM dart_financial_row"
            " WHERE rcept_no IS NOT NULL AND trim(rcept_no) != ''"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT DISTINCT rcept_no, corp_code, bsns_year, reprt_code"
            " FROM dart_financial_row"
            " WHERE rcept_no IS NOT NULL AND trim(rcept_no) != '' AND bsns_year = ?",
            (year,),
        ).fetchall()
    return tuple(
        sorted(
            (
                FinancialIdentity(
                    rcept_no=str(row[0]),
                    corp_code=row[1],
                    bsns_year=row[2],
                    reprt_code=row[3],
                )
                for row in rows
            ),
            key=lambda item: (
                item.rcept_no,
                item.corp_code or "",
                item.bsns_year or "",
                item.reprt_code or "",
            ),
        )
    )


def _listed_backfill_eligibility(conn: sqlite3.Connection, corp_code: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM dart_corp"
        " WHERE corp_code = ? AND stock_code IS NOT NULL AND trim(stock_code) != ''",
        (corp_code,),
    ).fetchone()
    return row is not None


def _classify_regular_filing(
    report_nm: str, fiscal_month: int | None
) -> tuple[str, str, bool] | None:
    """Resolve a periodic filing without the legacy 03/09 shortcut.

    Annual and half-year codes are inherent in their report kind.  A quarter
    needs a proven fiscal month: without one an L1a-only reconciliation must
    exclude it rather than silently turning a June-year-end 1Q into 3Q.
    """
    canonical, is_correction = normalize_report_name(report_nm)
    suffix = parse_report_suffix(canonical)
    if suffix is None:
        return None
    if suffix.report_kind == "사업보고서":
        return "11011", suffix.suffix_year, is_correction
    if suffix.report_kind == "반기보고서":
        return "11012", suffix.suffix_year, is_correction
    if fiscal_month is None:
        return None
    resolved = resolve_identity(report_nm=canonical, fiscal_month=fiscal_month)
    if not isinstance(resolved, ReportIdentity):
        return None
    return resolved.reprt_code, resolved.bsns_year, is_correction


def reconcile_year(
    conn: sqlite3.Connection,
    year: str,
    *,
    fiscal_month_by_corp: Mapping[str, int] | None = None,
    sample_size: int | None = None,
) -> ReconciliationResult:
    """Run both directions of the 2025-style DART coverage diagnostic.

    ``sample_size`` is accepted for API convenience; counts always remain
    complete.  Callers can slice the deterministically sorted tuples for
    presentation without changing strict-mode semantics.
    """
    financial = dedupe_financial_rows(conn, year=year)
    financial_receipts = {item.rcept_no for item in financial}
    filing_receipts = {
        row[0]
        for row in conn.execute(
            "SELECT rcept_no FROM dart_filing WHERE rcept_no IS NOT NULL AND trim(rcept_no) != ''"
        )
    }
    missing_finance = tuple(
        MissingFinancialFiling(
            rcept_no=item.rcept_no,
            corp_code=item.corp_code,
            bsns_year=item.bsns_year,
            reprt_code=item.reprt_code,
        )
        for item in financial
        if item.rcept_no not in filing_receipts
    )

    # Index all finance receipts by report identity so an absent original can
    # be distinguished from a filing whose alternate/correction was fetched.
    alternate_index: dict[tuple[str, str, str], list[str]] = {}
    for item in financial:
        if item.corp_code and item.bsns_year and item.reprt_code:
            alternate_index.setdefault(
                (item.corp_code, item.bsns_year, item.reprt_code), []
            ).append(item.rcept_no)
    for values in alternate_index.values():
        values.sort()

    absent_regular: list[RegularFilingDiagnostic] = []
    proven_months = fiscal_month_by_corp or {}
    filing_rows = conn.execute(
        "SELECT rcept_no, corp_code, report_nm FROM dart_filing"
        " WHERE rcept_no IS NOT NULL AND corp_code IS NOT NULL"
        " ORDER BY rcept_no, corp_code"
    ).fetchall()
    for row in filing_rows:
        raw_name = str(row[2] or "")
        classified = _classify_regular_filing(raw_name, proven_months.get(str(row[1])))
        if classified is None:
            continue
        reprt_code, filing_year, is_correction = classified
        if filing_year != year:
            continue
        receipt = str(row[0])
        corp_code = str(row[1])
        if receipt in financial_receipts:
            continue
        alternatives = alternate_index.get((corp_code, filing_year, reprt_code), [])
        alternate = next((value for value in alternatives if value != receipt), None)
        absent_regular.append(
            RegularFilingDiagnostic(
                rcept_no=receipt,
                corp_code=corp_code,
                bsns_year=filing_year,
                reprt_code=reprt_code,
                report_nm=raw_name,
                is_correction=is_correction,
                listed_backfill_eligible=_listed_backfill_eligibility(conn, corp_code),
                alternate_financial_rcept_no=alternate,
            )
        )

    missing_finance = tuple(
        sorted(
            missing_finance,
            key=lambda item: (
                item.rcept_no,
                item.corp_code or "",
                item.bsns_year or "",
                item.reprt_code or "",
            ),
        )
    )
    absent_regular = sorted(absent_regular)
    if sample_size is not None and sample_size < 0:
        raise ValueError("sample_size must be non-negative")
    finance_sample = missing_finance if sample_size is None else missing_finance[:sample_size]
    regular_sample = absent_regular if sample_size is None else absent_regular[:sample_size]
    return ReconciliationResult(
        year=year,
        financial_identities=financial,
        missing_finance_filings=missing_finance,
        missing_regular_finance=tuple(absent_regular),
        missing_finance_sample=finance_sample,
        regular_missing_sample=tuple(regular_sample),
    )


# A concise alias for callers that do not need to emphasize the year.
reconcile = reconcile_year
