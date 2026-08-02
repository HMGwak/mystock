"""Derive periodic filing facts using the proven L1b fiscal calendar.

Filing history is useful metadata, but never decides which financial API
payload is current.  A report is admitted only when its name resolves through
``domain.periodic_report_identity`` with the company-year fiscal month already
materialized by the A-stage calendar.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from mystock.db.derive import attached_layer1a, l1b_write_transaction
from mystock.domain.periodic_report_identity import (
    ReportIdentity,
    correction_kind,
    normalize_report_name,
    resolve_identity,
)


def _date_iso(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()
    if len(value) == 8 and value.isdigit():
        return f"{value[:4]}-{value[4:6]}-{value[6:8]}"
    raise ValueError(f"invalid DART receipt date: {value!r}")


def _classify(report_nm: str | None, fiscal_month: int) -> tuple[str, str, int, str | None] | None:
    """Resolve one filing with a *proven* fiscal month; never guess quarters."""
    raw = report_nm or ""
    canonical, had_prefix = normalize_report_name(raw)
    resolved = resolve_identity(report_nm=canonical, fiscal_month=fiscal_month)
    if not isinstance(resolved, ReportIdentity):
        return None
    return (
        resolved.bsns_year,
        resolved.reprt_code,
        int(had_prefix),
        correction_kind(raw),
    )


def derive_filing(
    l1b_conn: sqlite3.Connection, layer1a_db_path: Path | str, *, commit: bool = True
) -> int:
    """Rebuild periodic filing metadata for proven company-year identities.

    Cells absent from ``l1b_dart_fiscal_calendar`` are already represented by
    the identity quarantine.  They are not classified with ``acc_mt`` as a
    fallback because that can silently invert non-December quarters.
    """
    with (
        attached_layer1a(l1b_conn, layer1a_db_path),
        l1b_write_transaction(l1b_conn, commit=commit),
    ):
        calendars = {
            (str(row["corp_code"]), str(row["bsns_year"])): int(row["fiscal_month"])
            for row in l1b_conn.execute(
                "SELECT corp_code, bsns_year, fiscal_month FROM l1b_dart_fiscal_calendar"
            )
        }
        rows = l1b_conn.execute(
            "SELECT rcept_no, corp_code, report_nm, rcept_dt FROM l1a.dart_filing"
        ).fetchall()
        l1b_conn.execute("DELETE FROM l1b_dart_filing")
        inserted = 0
        for row in rows:
            if not row["rcept_no"] or not row["corp_code"]:
                continue
            # A report suffix supplies its business year only after resolving
            # it.  Try calendar cells belonging to this corporation; at most
            # one can match both suffix year and the proven report code.
            candidates = [
                (year, month)
                for (corp, year), month in calendars.items()
                if corp == row["corp_code"]
            ]
            matches = [_classify(row["report_nm"], month) for year, month in candidates]
            matches = [
                result
                for (year, _month), result in zip(candidates, matches, strict=True)
                if result is not None and result[0] == year
            ]
            if len(matches) != 1:
                continue
            year, code, corrected, kind = matches[0]
            l1b_conn.execute(
                """INSERT INTO l1b_dart_filing
                   (rcept_no, corp_code, bsns_year, reprt_code, rcept_date,
                    is_correction, correction_kind)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    row["rcept_no"],
                    row["corp_code"],
                    year,
                    code,
                    _date_iso(row["rcept_dt"]),
                    corrected,
                    kind,
                ),
            )
            inserted += 1
        return inserted
