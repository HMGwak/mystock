"""Materialize report-grain fiscal identity failures into quarantine."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from mystock.db.derive import attached_layer1a, l1b_write_transaction
from mystock.db.derive.fiscal_calendar import (
    FiscalCalendarAnalysis,
    _analyze_attached,
    _evidence_json,
)
from mystock.domain.periodic_report_identity import (
    UnresolvedFiscalPeriod,
    parse_report_suffix,
)

DETECTOR_VERSION = "fiscal-period-v2"


@dataclass(frozen=True, slots=True)
class IdentityAuditResult:
    """Summary returned after rebuilding identity quarantine."""

    target_cells: int
    quarantined_cells: int
    blocked_cells: int
    warning_cells: int
    by_reason: dict[str, int]


def _unblock_condition(reason: str) -> str:
    return json.dumps(
        {"requires": [reason]},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _quarantine_rows(analysis: FiscalCalendarAnalysis) -> list[tuple[str | int | None, ...]]:
    rows: list[tuple[str | int | None, ...]] = []
    for period in analysis.periods:
        resolution = period.resolution
        if not isinstance(resolution, UnresolvedFiscalPeriod):
            continue
        suffix = parse_report_suffix(resolution.report.report_nm)
        if suffix is None:
            raise RuntimeError("parsed unresolved report lost its suffix")
        reason = resolution.unresolved_reason
        rows.append(
            (
                period.corp_code,
                resolution.report.dart_bsns_year,
                resolution.report.rcept_no,
                resolution.report.report_nm,
                resolution.report.reprt_code,
                suffix.suffix_year,
                suffix.suffix_month,
                None,
                None,
                reason,
                1,
                _evidence_json(resolution),
                DETECTOR_VERSION,
                "open",
                None,
                reason,
                _unblock_condition(reason),
            )
        )
    for invalid in analysis.invalid_reports:
        report = invalid.report
        reason = "unmapped_suffix"
        rows.append(
            (
                invalid.corp_code,
                report.dart_bsns_year,
                report.rcept_no,
                report.report_nm,
                report.reprt_code,
                None,
                None,
                None,
                None,
                reason,
                1,
                json.dumps(
                    {"rcept_no": report.rcept_no, "report_nm": report.report_nm},
                    ensure_ascii=False,
                    separators=(",", ":"),
                    sort_keys=True,
                ),
                DETECTOR_VERSION,
                "open",
                None,
                reason,
                _unblock_condition(reason),
            )
        )
    return sorted(rows, key=lambda row: (str(row[0]), str(row[1]), str(row[2])))


def _write_quarantine(
    conn: sqlite3.Connection, analysis: FiscalCalendarAnalysis
) -> IdentityAuditResult:
    rows = _quarantine_rows(analysis)
    conn.execute("DELETE FROM identity_quarantine")
    conn.executemany(
        """
        INSERT INTO identity_quarantine (
            corp_code, dart_bsns_year, rcept_no, report_nm, reprt_code_financial,
            report_suffix_year, report_suffix_month, acc_mt_observed,
            inferred_fiscal_month, reason_code, blocks_calculation, evidence_json,
            detector_version, resolution_status, resolution_note, unblock_criterion,
            unblock_condition_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    by_reason = dict(sorted(Counter(str(row[9]) for row in rows).items()))
    return IdentityAuditResult(
        target_cells=len(analysis.periods) + len(analysis.invalid_reports),
        quarantined_cells=len(rows),
        blocked_cells=len(rows),
        warning_cells=0,
        by_reason=by_reason,
    )


def derive_identity_audit(
    l1b_conn: sqlite3.Connection, layer1a_db_path: Path | str, *, commit: bool = True
) -> IdentityAuditResult:
    """Rebuild prefix-free quarantine from read-only attached L1a data."""
    with (
        attached_layer1a(l1b_conn, layer1a_db_path),
        l1b_write_transaction(l1b_conn, commit=commit),
    ):
        return _write_quarantine(l1b_conn, _analyze_attached(l1b_conn))
