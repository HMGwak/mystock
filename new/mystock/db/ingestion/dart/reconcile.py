"""Read-only consistency checks between DART filings and financial rows.

The checks intentionally operate on the L1a tables and return deterministic
tuples.  They do not update either the database or the append-only raw store.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from mystock.db.ingestion.dart.client import classify_periodic_report, normalize_report_name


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
class StaleFinancial:
    """A (corp, year, report) combo whose captured data predates a later
    correction filing - the correction's rcept_no was never fetched."""

    corp_code: str
    bsns_year: str
    reprt_code: str
    latest_rcept_no: str
    latest_rcept_dt: str
    captured_rcept_nos: tuple[str, ...]


def stale_financials(conn: sqlite3.Connection, year: str) -> tuple[StaleFinancial, ...]:
    """Combos where a correction filing outran the captured financial data.

    For each periodic filing group, the latest receipt by rcept_dt is what
    ``fnlttSinglAcntAll.json`` should now return. If that receipt's rcept_no
    was never captured in ``dart_financial_row`` for the combo - but some
    other (older) receipt was - the captured data is stale.
    """
    latest: dict[tuple[str, str, str], tuple[str, str]] = {}  # combo -> (rcept_dt, rcept_no)
    filing_rows = conn.execute(
        "SELECT rcept_no, corp_code, report_nm, rcept_dt FROM dart_filing"
        " WHERE rcept_no IS NOT NULL AND corp_code IS NOT NULL"
    ).fetchall()
    for rcept_no, corp_code, report_nm, rcept_dt in filing_rows:
        canonical, _ = normalize_report_name(str(report_nm or ""))
        classified = classify_periodic_report(canonical)
        if classified is None:
            continue
        reprt_code, bsns_year = classified
        if bsns_year != year:
            continue
        key = (corp_code, bsns_year, reprt_code)
        rcept_dt = str(rcept_dt or "")
        current = latest.get(key)
        # Tie-break on rcept_no: DART receipt numbers are chronological within
        # a day, so this is deterministic even for same-day corrections.
        if current is None or (rcept_dt, rcept_no) > current:
            latest[key] = (rcept_dt, str(rcept_no))

    captured: dict[tuple[str, str, str], set[str]] = {}
    for rcept_no, corp_code, bsns_year, reprt_code in conn.execute(
        "SELECT DISTINCT rcept_no, corp_code, bsns_year, reprt_code FROM dart_financial_row"
        " WHERE bsns_year = ? AND rcept_no IS NOT NULL AND trim(rcept_no) != ''",
        (year,),
    ):
        captured.setdefault((corp_code, bsns_year, reprt_code), set()).add(str(rcept_no))

    stale = []
    for (corp_code, bsns_year, reprt_code), (rcept_dt, rcept_no) in latest.items():
        captured_set = captured.get((corp_code, bsns_year, reprt_code))
        if not captured_set:
            continue  # nothing captured yet at all - ordinary backfill gap, not staleness
        if rcept_no in captured_set:
            continue  # already have the latest receipt
        stale.append(
            StaleFinancial(
                corp_code=corp_code,
                bsns_year=bsns_year,
                reprt_code=reprt_code,
                latest_rcept_no=rcept_no,
                latest_rcept_dt=rcept_dt,
                captured_rcept_nos=tuple(sorted(captured_set)),
            )
        )
    return tuple(sorted(stale))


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


def reconcile_year(
    conn: sqlite3.Connection, year: str, *, sample_size: int | None = None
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
            "SELECT rcept_no FROM dart_filing"
            " WHERE rcept_no IS NOT NULL AND trim(rcept_no) != ''"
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
    filing_rows = conn.execute(
        "SELECT rcept_no, corp_code, report_nm FROM dart_filing"
        " WHERE rcept_no IS NOT NULL AND corp_code IS NOT NULL"
        " ORDER BY rcept_no, corp_code"
    ).fetchall()
    for row in filing_rows:
        raw_name = str(row[2] or "")
        canonical, is_correction = normalize_report_name(raw_name)
        classified = classify_periodic_report(canonical)
        if classified is None:
            continue
        reprt_code, filing_year = classified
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
