"""Derive periodic filing facts using the proven L1b fiscal calendar.

Filing history is useful metadata, but never decides which financial API
payload is current.  A report is admitted only when its name resolves through
``domain.periodic_report_identity`` with the company-year fiscal month already
materialized by the A-stage calendar.
"""

from __future__ import annotations

import calendar
import sqlite3
from pathlib import Path

from mystock.db.derive import attached_layer1a, l1b_write_transaction
from mystock.domain.periodic_report_identity import (
    ReportIdentity,
    correction_kind,
    normalize_report_name,
    parse_report_suffix,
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
    """Rebuild periodic filing history without using display fiscal metadata."""
    with (
        attached_layer1a(l1b_conn, layer1a_db_path),
        l1b_write_transaction(l1b_conn, commit=commit),
    ):
        period_codes: dict[tuple[str, str], set[str]] = {}
        for period in l1b_conn.execute(
            "SELECT corp_code, period_end, reprt_code FROM fiscal_period"
        ):
            period_codes.setdefault(
                (str(period["corp_code"]), str(period["period_end"])), set()
            ).add(str(period["reprt_code"]))
        rows = l1b_conn.execute(
            "SELECT rcept_no, corp_code, report_nm, rcept_dt FROM l1a.dart_filing"
        ).fetchall()
        l1b_conn.execute("DELETE FROM filing")
        inserted = 0
        for row in rows:
            if not row["rcept_no"] or not row["corp_code"]:
                continue
            raw_name = str(row["report_nm"] or "")
            suffix = parse_report_suffix(raw_name)
            if suffix is None:
                continue
            if suffix.report_kind == "사업보고서":
                code = "11011"
            elif suffix.report_kind == "반기보고서":
                code = "11012"
            else:
                last_day = calendar.monthrange(
                    int(suffix.suffix_year), int(suffix.suffix_month)
                )[1]
                end = f"{suffix.suffix_year}-{suffix.suffix_month}-{last_day:02d}"
                candidates = period_codes.get((str(row["corp_code"]), end), set()) & {
                    "11013",
                    "11014",
                }
                if len(candidates) != 1:
                    continue
                code = next(iter(candidates))
            _canonical, corrected = normalize_report_name(raw_name)
            l1b_conn.execute(
                """INSERT INTO filing
                   (rcept_no, corp_code, dart_bsns_year, reprt_code, rcept_date,
                    is_correction, correction_kind)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    row["rcept_no"],
                    row["corp_code"],
                    suffix.suffix_year,
                    code,
                    _date_iso(row["rcept_dt"]),
                    int(corrected),
                    correction_kind(raw_name),
                ),
            )
            inserted += 1
        return inserted
