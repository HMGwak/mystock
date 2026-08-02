"""Derive the proven fiscal calendar for every L1a financial cell.

This stage emits no identity reason codes; those belong to
``identity_audit.py``.  Its only input is the immutable L1a database and its
only output is ``l1b_dart_fiscal_calendar``.  In particular, a carry-forward
is accepted only after every filing in the current cell is resolved with the
carried month.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from mystock.db.derive import attached_layer1a, l1b_write_transaction
from mystock.domain.period import annual_period_months, period_end, period_start
from mystock.domain.periodic_report_identity import (
    ReportIdentity,
    ReportSuffix,
    parse_report_suffix,
    resolve_identity,
)

_ANNUAL_CODE = "11011"


@dataclass(frozen=True)
class CellFiling:
    """One distinct financial receipt observed in a company-year cell."""

    corp_code: str
    bsns_year: str
    rcept_no: str
    reprt_code: str | None
    report_nm: str | None
    rcept_dt: str | None

    @property
    def suffix(self) -> ReportSuffix | None:
        return parse_report_suffix(self.report_nm or "")


@dataclass(frozen=True)
class Validation:
    """Results of resolving every filing against one candidate month."""

    code_failures: tuple[CellFiling, ...]
    year_failures: tuple[CellFiling, ...]

    @property
    def code_consistent(self) -> bool:
        return not self.code_failures

    @property
    def cell_consistent(self) -> bool:
        """A filing cell is proven only when code and suffix year both match."""
        return not self.code_failures and not self.year_failures


@dataclass(frozen=True)
class CalendarDecision:
    """The deterministic decision for one company-year cell."""

    corp_code: str
    bsns_year: str
    filings: tuple[CellFiling, ...]
    acc_mt_observed: int | None
    fiscal_month: int | None
    source: str | None
    evidence_rcept_no: str | None
    verified_filings: int
    reason_code: str | None
    validation: Validation | None
    annual_months: tuple[int, ...]
    prior_fiscal_month: int | None


@dataclass(frozen=True)
class FiscalCalendarAnalysis:
    """In-memory analysis shared by calendar and identity-audit writers."""

    cells: tuple[tuple[str, str], ...]
    decisions: dict[tuple[str, str], CalendarDecision]
    accepted: dict[tuple[str, str], CalendarDecision]


@dataclass(frozen=True)
class FiscalCalendarResult:
    """Summary returned after materializing the calendar."""

    target_cells: int
    confirmed: int
    annual_report: int
    carried_forward: int
    blocked: int


def _observed_acc_mt(value: object) -> int | None:
    if value is None:
        return None
    try:
        month = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return month if 1 <= month <= 12 else None


def _load_cells(
    conn: sqlite3.Connection,
) -> tuple[dict[tuple[str, str], tuple[CellFiling, ...]], dict[str, int | None]]:
    """Read financial cells and the latest profile snapshot from attached L1a."""
    rows = conn.execute(
        """
        SELECT DISTINCT
            fr.corp_code, fr.bsns_year, fr.rcept_no, fr.reprt_code,
            f.report_nm, f.rcept_dt
        FROM l1a.dart_financial_row AS fr
        LEFT JOIN l1a.dart_filing AS f ON f.rcept_no = fr.rcept_no
        WHERE fr.corp_code IS NOT NULL AND fr.bsns_year IS NOT NULL
        ORDER BY fr.corp_code, fr.bsns_year, fr.rcept_no, fr.reprt_code
        """
    ).fetchall()
    grouped: dict[tuple[str, str], list[CellFiling]] = {}
    for row in rows:
        corp_code = str(row["corp_code"])
        bsns_year = str(row["bsns_year"])
        rcept_no = str(row["rcept_no"] or f"__missing__:{corp_code}:{bsns_year}")
        grouped.setdefault((corp_code, bsns_year), []).append(
            CellFiling(
                corp_code=corp_code,
                bsns_year=bsns_year,
                rcept_no=rcept_no,
                reprt_code=row["reprt_code"],
                report_nm=row["report_nm"],
                rcept_dt=row["rcept_dt"],
            )
        )

    profile_rows = conn.execute(
        """
        SELECT dc.corp_code, dc.acc_mt
        FROM l1a.dart_company AS dc
        WHERE dc.fetch_id = (
            SELECT MAX(dc2.fetch_id)
            FROM l1a.dart_company AS dc2
            WHERE dc2.corp_code = dc.corp_code
        )
        ORDER BY dc.corp_code
        """
    ).fetchall()
    acc_months = {str(row["corp_code"]): _observed_acc_mt(row["acc_mt"]) for row in profile_rows}
    return {key: tuple(value) for key, value in grouped.items()}, acc_months


def _validate(filings: tuple[CellFiling, ...], fiscal_month: int) -> Validation:
    code_failures: list[CellFiling] = []
    year_failures: list[CellFiling] = []
    for filing in filings:
        parsed = filing.suffix
        resolved = resolve_identity(report_nm=filing.report_nm or "", fiscal_month=fiscal_month)
        if not isinstance(resolved, ReportIdentity) or resolved.reprt_code != filing.reprt_code:
            code_failures.append(filing)
        if parsed is not None and parsed.suffix_year != filing.bsns_year:
            year_failures.append(filing)
    return Validation(tuple(code_failures), tuple(year_failures))


def _annual_months(filings: tuple[CellFiling, ...]) -> tuple[int, ...]:
    months = {
        int(filing.suffix.suffix_month)
        for filing in filings
        if filing.reprt_code == _ANNUAL_CODE
        and filing.suffix is not None
        and filing.suffix.report_kind == "사업보고서"
    }
    return tuple(sorted(months))


def _prior_accepted(
    accepted: dict[tuple[str, str], CalendarDecision], corp_code: str, bsns_year: str
) -> list[CalendarDecision]:
    return sorted(
        (
            decision
            for (corp, year), decision in accepted.items()
            if corp == corp_code and year < bsns_year
        ),
        key=lambda decision: decision.bsns_year,
    )


def _immediate_prior_accepted(
    accepted: dict[tuple[str, str], CalendarDecision], corp_code: str, bsns_year: str
) -> CalendarDecision | None:
    """Return the accepted decision for the immediately prior calendar year.

    Carry-forward must not skip an unresolved year: an older accepted cell is
    insufficient evidence for the current year's fiscal month.
    """
    try:
        previous_year = str(int(bsns_year) - 1)
    except (TypeError, ValueError):
        return None
    return accepted.get((corp_code, previous_year))


def _analyze_attached(conn: sqlite3.Connection) -> FiscalCalendarAnalysis:
    cells_by_key, acc_months = _load_cells(conn)
    decisions: dict[tuple[str, str], CalendarDecision] = {}
    accepted: dict[tuple[str, str], CalendarDecision] = {}

    for key in sorted(cells_by_key):
        corp_code, bsns_year = key
        filings = cells_by_key[key]
        observed_acc = acc_months.get(corp_code)
        annual_months = _annual_months(filings)
        immediate_prior = _immediate_prior_accepted(accepted, corp_code, bsns_year)
        # Retain the existing accepted-history consistency check, but never
        # let it bypass an unresolved immediately preceding year.
        prior = (
            _prior_accepted(accepted, corp_code, bsns_year) if immediate_prior is not None else []
        )
        prior_month = prior[-1].fiscal_month if prior else None

        fiscal_month: int | None = None
        source: str | None = None
        evidence: str | None = None
        verified = 0
        reason: str | None = None
        validation: Validation | None = None

        if len(annual_months) > 1:
            reason = "FISCAL_CHANGE"
        elif len(annual_months) == 1:
            fiscal_month = annual_months[0]
            validation = _validate(filings, fiscal_month)
            if validation.code_consistent and not validation.year_failures:
                source = "annual_report"
                evidence = next(
                    filing.rcept_no
                    for filing in filings
                    if filing.reprt_code == _ANNUAL_CODE
                    and filing.suffix is not None
                    and int(filing.suffix.suffix_month) == fiscal_month
                )
                verified = len(filings)
            else:
                reason = "CELL_INCONSISTENT" if validation.code_failures else "API_YEAR_MISMATCH"
        else:
            if not prior:
                reason = "NO_FISCAL_EVIDENCE"
            else:
                history = {decision.fiscal_month for decision in prior}
                if len(history) != 1:
                    reason = "FISCAL_CHANGE"
                else:
                    fiscal_month = prior_month
                    if observed_acc != fiscal_month:
                        reason = "ACC_MT_MISMATCH"
                    else:
                        validation = _validate(filings, fiscal_month)
                        if validation.cell_consistent:
                            source = "carried_forward"
                            verified = len(filings)
                        else:
                            reason = (
                                "CELL_INCONSISTENT"
                                if validation.code_failures
                                else "API_YEAR_MISMATCH"
                            )

        decision = CalendarDecision(
            corp_code=corp_code,
            bsns_year=bsns_year,
            filings=filings,
            acc_mt_observed=observed_acc,
            fiscal_month=fiscal_month if source is not None else fiscal_month,
            source=source,
            evidence_rcept_no=evidence,
            verified_filings=verified,
            reason_code=reason,
            validation=validation,
            annual_months=annual_months,
            prior_fiscal_month=prior_month,
        )
        decisions[key] = decision
        if source is not None:
            accepted[key] = decision

    return FiscalCalendarAnalysis(tuple(sorted(cells_by_key)), decisions, accepted)


def analyze_fiscal_calendar(
    l1b_conn: sqlite3.Connection, layer1a_db_path: Path | str
) -> FiscalCalendarAnalysis:
    """Analyze L1a cells without changing either source or destination table."""
    with attached_layer1a(l1b_conn, layer1a_db_path):
        return _analyze_attached(l1b_conn)


def _calendar_dates(
    decision: CalendarDecision,
    accepted: dict[tuple[str, str], CalendarDecision],
) -> tuple[date, date, int]:
    if decision.fiscal_month is None:
        raise ValueError("cannot calculate dates for an unconfirmed fiscal cell")
    end = period_end(decision.bsns_year, _ANNUAL_CODE, decision.fiscal_month)
    prior = _prior_accepted(accepted, decision.corp_code, decision.bsns_year)
    previous_end = None
    previous_year = str(int(decision.bsns_year) - 1)
    consecutive = next(
        (candidate for candidate in prior if candidate.bsns_year == previous_year),
        None,
    )
    if consecutive is not None and consecutive.fiscal_month != decision.fiscal_month:
        previous = consecutive
        if previous.fiscal_month is None:
            raise ValueError("accepted fiscal cell has no fiscal month")
        previous_end = period_end(previous.bsns_year, _ANNUAL_CODE, previous.fiscal_month)
    months = annual_period_months(previous_end, end)
    start = period_start(end, months)
    if start is None:
        raise ValueError("annual fiscal calendar period must have a start date")
    return start, end, months


def _write_calendar(conn: sqlite3.Connection, analysis: FiscalCalendarAnalysis) -> int:
    conn.execute("DELETE FROM l1b_dart_fiscal_calendar")
    written = 0
    for key in analysis.cells:
        decision = analysis.decisions[key]
        if decision.source is None:
            continue
        start, end, months = _calendar_dates(decision, analysis.accepted)
        conn.execute(
            """
            INSERT INTO l1b_dart_fiscal_calendar (
                corp_code, bsns_year, fiscal_month, period_start, period_end,
                period_months, source, evidence_rcept_no, acc_mt_observed,
                verified_filings
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                decision.corp_code,
                decision.bsns_year,
                decision.fiscal_month,
                start.isoformat(),
                end.isoformat(),
                months,
                decision.source,
                decision.evidence_rcept_no,
                decision.acc_mt_observed,
                decision.verified_filings,
            ),
        )
        written += 1
    return written


def derive_fiscal_calendar(
    l1b_conn: sqlite3.Connection, layer1a_db_path: Path | str, *, commit: bool = True
) -> FiscalCalendarResult:
    """Rebuild the proven fiscal calendar from read-only attached L1a data."""
    with (
        attached_layer1a(l1b_conn, layer1a_db_path),
        l1b_write_transaction(l1b_conn, commit=commit),
    ):
        analysis = _analyze_attached(l1b_conn)
        confirmed = _write_calendar(l1b_conn, analysis)
        annual = sum(d.source == "annual_report" for d in analysis.decisions.values())
        carried = sum(d.source == "carried_forward" for d in analysis.decisions.values())
        return FiscalCalendarResult(
            target_cells=len(analysis.cells),
            confirmed=confirmed,
            annual_report=annual,
            carried_forward=carried,
            blocked=len(analysis.cells) - confirmed,
        )
