"""Derive report-grain fiscal identity from immutable L1a suffix evidence."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from mystock.db.derive import attached_layer1a, l1b_write_transaction
from mystock.domain.periodic_report_identity import (
    FiscalPeriodResolution,
    FiscalReport,
    ResolvedFiscalPeriod,
    parse_report_suffix,
    resolve_fiscal_periods,
)

_REPORT_CODES = frozenset({"11013", "11012", "11014", "11011"})


@dataclass(frozen=True, slots=True)
class AnalyzedFiscalPeriod:
    """One corporation's pure fiscal-period resolution."""

    corp_code: str
    resolution: FiscalPeriodResolution


@dataclass(frozen=True, slots=True)
class InvalidFiscalReport:
    """A financial report whose suffix cannot supply a period-end key."""

    corp_code: str
    report: FiscalReport


@dataclass(frozen=True, slots=True)
class FiscalCalendarAnalysis:
    """In-memory report-grain identity analysis shared with the audit writer."""

    periods: tuple[AnalyzedFiscalPeriod, ...]
    invalid_reports: tuple[InvalidFiscalReport, ...]


@dataclass(frozen=True, slots=True)
class FiscalCalendarResult:
    """Summary returned after materializing fiscal periods."""

    target_cells: int
    confirmed: int
    annual_report: int
    carried_forward: int
    unresolved: int


def _load_reports(conn: sqlite3.Connection) -> tuple[tuple[str, FiscalReport], ...]:
    rows = conn.execute(
        """
        SELECT DISTINCT
            fr.corp_code, fr.bsns_year, fr.rcept_no, fr.reprt_code, f.report_nm
        FROM l1a.dart_financial_row AS fr
        LEFT JOIN l1a.dart_filing AS f ON f.rcept_no = fr.rcept_no
        WHERE fr.corp_code IS NOT NULL
          AND fr.bsns_year IS NOT NULL
          AND fr.rcept_no IS NOT NULL
          AND fr.reprt_code IS NOT NULL
        ORDER BY fr.corp_code, fr.rcept_no, fr.reprt_code
        """
    ).fetchall()
    return tuple(
        (
            str(row["corp_code"]),
            FiscalReport(
                dart_bsns_year=str(row["bsns_year"]),
                rcept_no=str(row["rcept_no"]),
                reprt_code=str(row["reprt_code"]),
                report_nm=str(row["report_nm"] or ""),
            ),
        )
        for row in rows
    )


def _analyze_attached(conn: sqlite3.Connection) -> FiscalCalendarAnalysis:
    grouped: defaultdict[str, list[FiscalReport]] = defaultdict(list)
    invalid: list[InvalidFiscalReport] = []
    for corp_code, report in _load_reports(conn):
        if report.reprt_code not in _REPORT_CODES or parse_report_suffix(report.report_nm) is None:
            invalid.append(InvalidFiscalReport(corp_code, report))
        else:
            grouped[corp_code].append(report)

    periods = [
        AnalyzedFiscalPeriod(corp_code, resolution)
        for corp_code in sorted(grouped)
        for resolution in resolve_fiscal_periods(tuple(grouped[corp_code]))
    ]
    return FiscalCalendarAnalysis(tuple(periods), tuple(invalid))


def analyze_fiscal_calendar(
    l1b_conn: sqlite3.Connection, layer1a_db_path: Path | str
) -> FiscalCalendarAnalysis:
    """Analyze L1a reports without mutating source or destination."""
    with attached_layer1a(l1b_conn, layer1a_db_path):
        return _analyze_attached(l1b_conn)


def _evidence_json(resolution: FiscalPeriodResolution) -> str:
    suffix = parse_report_suffix(resolution.report.report_nm)
    if suffix is None:
        raise RuntimeError("parsed fiscal resolution lost its report suffix")
    classification = None
    prior = None
    reason = None
    if isinstance(resolution, ResolvedFiscalPeriod):
        classification = resolution.classification_rcept_no
        prior = (
            resolution.prior_proven_fye.isoformat()
            if resolution.prior_proven_fye is not None
            else None
        )
    else:
        reason = resolution.unresolved_reason
    return json.dumps(
        {
            "classification_rcept_no": classification,
            "prior_proven_fye": prior,
            "rcept_no": resolution.report.rcept_no,
            "report_nm": resolution.report.report_nm,
            "suffix_month": suffix.suffix_month,
            "suffix_year": suffix.suffix_year,
            "unresolved_reason": reason,
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _row(period: AnalyzedFiscalPeriod) -> tuple[str | int | None, ...]:
    resolution = period.resolution
    if isinstance(resolution, ResolvedFiscalPeriod):
        return (
            period.corp_code,
            resolution.period_end.isoformat(),
            resolution.report.reprt_code,
            resolution.report.dart_bsns_year,
            resolution.period_start.isoformat(),
            resolution.period_months,
            resolution.fiscal_year,
            resolution.fiscal_quarter,
            resolution.fiscal_year_end.isoformat(),
            int(resolution.is_transition_period),
            "resolved",
            resolution.source,
            _evidence_json(resolution),
        )
    return (
        period.corp_code,
        resolution.period_end.isoformat(),
        resolution.report.reprt_code,
        resolution.report.dart_bsns_year,
        None,
        None,
        None,
        None,
        None,
        0,
        "unresolved",
        None,
        _evidence_json(resolution),
    )


def _write_calendar(conn: sqlite3.Connection, analysis: FiscalCalendarAnalysis) -> None:
    conn.execute("DELETE FROM fiscal_period")
    conn.executemany(
        """
        INSERT INTO fiscal_period (
            corp_code, period_end, reprt_code, dart_bsns_year, period_start,
            period_months, fiscal_year, fiscal_quarter, fiscal_year_end,
            is_transition_period, identity_status, source, evidence_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (_row(period) for period in analysis.periods),
    )


def derive_fiscal_calendar(
    l1b_conn: sqlite3.Connection, layer1a_db_path: Path | str, *, commit: bool = True
) -> FiscalCalendarResult:
    """Rebuild prefix-free fiscal periods from read-only attached L1a data."""
    with (
        attached_layer1a(l1b_conn, layer1a_db_path),
        l1b_write_transaction(l1b_conn, commit=commit),
    ):
        analysis = _analyze_attached(l1b_conn)
        _write_calendar(l1b_conn, analysis)
        resolved = [
            period.resolution
            for period in analysis.periods
            if isinstance(period.resolution, ResolvedFiscalPeriod)
        ]
        return FiscalCalendarResult(
            target_cells=len(analysis.periods),
            confirmed=len(resolved),
            annual_report=sum(item.source == "annual_report" for item in resolved),
            carried_forward=sum(item.source == "carried_forward" for item in resolved),
            unresolved=len(analysis.periods) - len(resolved),
        )
