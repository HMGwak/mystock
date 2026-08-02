"""Materialize A-stage identity anomalies into the L1b quarantine ledger.

The reason-code set here is deliberately distinct from the single-filing
conflicts emitted by ``domain.periodic_report_identity``.  A-stage codes
describe evidence collected across a whole company-year cell.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from mystock.db.derive import attached_layer1a, l1b_write_transaction
from mystock.db.derive.fiscal_calendar import (
    CalendarDecision,
    CellFiling,
    FiscalCalendarAnalysis,
    _analyze_attached,
)

DETECTOR_VERSION = "stage-a-v1"

# A cell can have several defects.  This order is stable so one ledger row
# cannot hide a different cause merely because SQL returned observations in a
# different order.  Structural proof failures take precedence over metadata
# hygiene because they are what decides whether the cell is calculable.
REASON_PRIORITY = (
    "NO_FISCAL_EVIDENCE",
    "FISCAL_CHANGE",
    "ACC_MT_MISMATCH",
    "CELL_INCONSISTENT",
    "API_YEAR_MISMATCH",
    "RECEIPT_INVALID",
)

_UNBLOCK_CRITERIA = {
    "NO_FISCAL_EVIDENCE": "이 회사의 이 회계연도 사업보고서가 수집되면 해제",
    "FISCAL_CHANGE": "결산월 변경이 확정되거나 해당 연도의 사업보고서가 수집되면 해제",
    "ACC_MT_MISMATCH": "dart_company.acc_mt가 증명된 결산월과 일치하도록 갱신되면 해제",
    "CELL_INCONSISTENT": "셀의 모든 재무행 공시가 증명된 결산월의 보고서 코드와 일치하면 해제",
    "API_YEAR_MISMATCH": "공시명 연도와 재무행 bsns_year가 일치하도록 원천 데이터가 정정되면 해제",
    "RECEIPT_INVALID": "rcept_dt가 유효한 YYYYMMDD 접수일로 수집되면 해제",
}

_UNBLOCK_CONDITIONS = {
    "NO_FISCAL_EVIDENCE": {"requires": ["annual_report_for_cell"]},
    "FISCAL_CHANGE": {"requires": ["annual_report_for_cell"]},
    "ACC_MT_MISMATCH": {"requires": ["acc_mt_matches_proven"]},
    "CELL_INCONSISTENT": {"requires": ["cell_filings_consistent"]},
    "API_YEAR_MISMATCH": {"requires": ["api_year_matches", "cell_filings_consistent"]},
    "RECEIPT_INVALID": {"requires": ["receipt_dates_valid"]},
}


@dataclass(frozen=True)
class IdentityAuditResult:
    """Summary returned after rebuilding the quarantine ledger."""

    target_cells: int
    quarantined_cells: int
    blocked_cells: int
    warning_cells: int
    by_reason: dict[str, int]


def _valid_receipt_date(value: str | None) -> bool:
    if value is None or len(value) != 8 or not value.isdigit():
        return False
    try:
        datetime.strptime(value, "%Y%m%d")
    except ValueError:
        return False
    return True


def unblock_condition_for_reason(reason_code: str) -> str:
    """Return the deterministic machine-evaluable unblock predicate JSON."""
    try:
        condition = _UNBLOCK_CONDITIONS[reason_code]
    except KeyError as exc:
        raise ValueError(f"unknown A-stage reason code: {reason_code!r}") from exc
    return json.dumps(condition, ensure_ascii=False, sort_keys=True)


def evaluate_unblock_condition(condition_json: str, decision: CalendarDecision) -> bool:
    """Evaluate a stored unblock predicate against a fresh cell decision.

    The normal rebuild removes resolved rows automatically.  This function is
    also exposed for tests and diagnostics so the same predicates can be
    evaluated without duplicating the detector's rules downstream.
    """
    try:
        condition = json.loads(condition_json)
        requirements = condition["requires"]
    except (TypeError, KeyError, json.JSONDecodeError):
        return False
    if not isinstance(requirements, list):
        return False

    validation = decision.validation
    checks = {
        "annual_report_for_cell": decision.source == "annual_report",
        "cell_filings_consistent": validation is not None and validation.cell_consistent,
        "acc_mt_matches_proven": (
            decision.source is not None
            and decision.fiscal_month is not None
            and decision.acc_mt_observed == decision.fiscal_month
        ),
        "api_year_matches": validation is not None and not validation.year_failures,
        "receipt_dates_valid": all(
            _valid_receipt_date(filing.rcept_dt) for filing in decision.filings
        ),
    }
    return all(
        isinstance(requirement, str) and checks.get(requirement, False)
        for requirement in requirements
    )


def _issues(decision: CalendarDecision) -> dict[str, list[CellFiling]]:
    issues: dict[str, list[CellFiling]] = {reason: [] for reason in REASON_PRIORITY}
    if decision.reason_code is not None:
        issues[decision.reason_code] = list(decision.filings)
    if decision.validation is not None and decision.validation.code_failures:
        issues["CELL_INCONSISTENT"] = list(decision.validation.code_failures)
    if decision.validation is not None:
        issues["API_YEAR_MISMATCH"] = list(decision.validation.year_failures)

    issues["RECEIPT_INVALID"] = [
        filing for filing in decision.filings if not _valid_receipt_date(filing.rcept_dt)
    ]

    # An annual report proves the month even when dart_company.acc_mt is stale
    # (this is the reason Manho Steel must not be derived from acc_mt alone).
    if len(decision.annual_months) == 1 and decision.acc_mt_observed != decision.annual_months[0]:
        issues["ACC_MT_MISMATCH"] = list(decision.filings)
    return issues


def _selected_filing(
    decision: CalendarDecision, reason: str, issues: dict[str, list[CellFiling]]
) -> CellFiling:
    candidates = issues.get(reason) or list(decision.filings)
    if reason == "ACC_MT_MISMATCH" and decision.annual_months:
        annual = [
            filing
            for filing in decision.filings
            if filing.reprt_code == "11011" and filing.suffix is not None
        ]
        if annual:
            return annual[0]
    return candidates[0]


def _evidence(decision: CalendarDecision, issues: dict[str, list[CellFiling]], reason: str) -> str:
    return json.dumps(
        {
            "annual_months": list(decision.annual_months),
            "decision_reason": decision.reason_code,
            "filings": [
                {
                    "rcept_no": filing.rcept_no,
                    "reprt_code": filing.reprt_code,
                    "report_nm": filing.report_nm,
                    "rcept_dt": filing.rcept_dt,
                }
                for filing in decision.filings
            ],
            "issue_receipts": {
                code: [filing.rcept_no for filing in values]
                for code, values in issues.items()
                if values
            },
            "selected_reason": reason,
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def _quarantine_rows(analysis: FiscalCalendarAnalysis) -> list[tuple[object, ...]]:
    rows: list[tuple[object, ...]] = []
    for key in analysis.cells:
        decision = analysis.decisions[key]
        issues = _issues(decision)
        reason = decision.reason_code or next(
            (candidate for candidate in REASON_PRIORITY if issues[candidate]), None
        )
        if reason is None:
            continue
        selected = _selected_filing(decision, reason, issues)
        suffix = selected.suffix
        rows.append(
            (
                decision.corp_code,
                decision.bsns_year,
                selected.rcept_no,
                selected.report_nm,
                selected.reprt_code,
                suffix.suffix_year if suffix is not None else None,
                suffix.suffix_month if suffix is not None else None,
                decision.acc_mt_observed,
                decision.fiscal_month,
                reason,
                int(decision.source is None),
                _evidence(decision, issues, reason),
                DETECTOR_VERSION,
                "open",
                None,
                _UNBLOCK_CRITERIA[reason],
                unblock_condition_for_reason(reason),
            )
        )
    return rows


def _write_quarantine(
    conn: sqlite3.Connection, analysis: FiscalCalendarAnalysis
) -> IdentityAuditResult:
    rows = _quarantine_rows(analysis)
    actual_calendar = {
        (row["corp_code"], row["bsns_year"])
        for row in conn.execute("SELECT corp_code, bsns_year FROM l1b_dart_fiscal_calendar")
    }
    expected_calendar = set(analysis.accepted)
    if actual_calendar != expected_calendar:
        raise RuntimeError(
            "l1b_dart_fiscal_calendar is stale or incomplete: "
            f"expected={len(expected_calendar)}, actual={len(actual_calendar)}"
        )
    conn.execute("DELETE FROM l1b_identity_quarantine")
    conn.executemany(
        """
        INSERT INTO l1b_identity_quarantine (
            corp_code, bsns_year, rcept_no, report_nm, reprt_code_financial,
            report_suffix_year, report_suffix_month, acc_mt_observed,
            inferred_fiscal_month, reason_code, blocks_calculation, evidence_json,
            detector_version, resolution_status, resolution_note, unblock_criterion,
            unblock_condition_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    mismatch = conn.execute(
        """
        SELECT COUNT(*)
        FROM l1b_identity_quarantine AS q
        LEFT JOIN l1b_dart_fiscal_calendar AS c
          ON c.corp_code = q.corp_code AND c.bsns_year = q.bsns_year
        WHERE q.blocks_calculation != CASE WHEN c.corp_code IS NULL THEN 1 ELSE 0 END
        """
    ).fetchone()[0]
    if mismatch:
        raise RuntimeError(
            f"identity quarantine disagrees with l1b_dart_fiscal_calendar: {mismatch} row(s)"
        )
    by_reason = dict(sorted(Counter(row[9] for row in rows).items()))
    return IdentityAuditResult(
        target_cells=len(analysis.cells),
        quarantined_cells=len(rows),
        blocked_cells=sum(row[10] for row in rows),
        warning_cells=sum(1 - row[10] for row in rows),
        by_reason=by_reason,
    )


def derive_identity_audit(
    l1b_conn: sqlite3.Connection, layer1a_db_path: Path | str, *, commit: bool = True
) -> IdentityAuditResult:
    """Rebuild the A-stage quarantine ledger from read-only attached L1a."""
    with (
        attached_layer1a(l1b_conn, layer1a_db_path),
        l1b_write_transaction(l1b_conn, commit=commit),
    ):
        analysis = _analyze_attached(l1b_conn)
        return _write_quarantine(l1b_conn, analysis)
