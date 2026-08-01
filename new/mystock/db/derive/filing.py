"""Derive periodic filing facts from L1a's immutable filing list."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from mystock.db.derive import attached_layer1a
from mystock.db.ingestion.dart.client import classify_periodic_report, normalize_report_name

_CORRECTION_RE = re.compile(r"^\[([^\]]+)\]")
_CORRECTION_KINDS = {"기재정정", "첨부정정", "첨부추가", "정정명령부과"}


def _date_iso(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()
    if len(value) == 8 and value.isdigit():
        return f"{value[:4]}-{value[4:6]}-{value[6:8]}"
    raise ValueError(f"invalid DART receipt date: {value!r}")


def _classify(report_nm: str | None) -> tuple[str, str, int, str | None] | None:
    canonical, had_prefix = normalize_report_name(report_nm or "")
    classified = classify_periodic_report(canonical)
    if classified is None:
        # Keep the existing classifier's contract: unknown report suffixes
        # are not periodic financial filings and are excluded, not guessed.
        return None
    reprt_code, bsns_year = classified
    match = _CORRECTION_RE.match((report_nm or "").strip())
    kind = match.group(1) if match and match.group(1) in _CORRECTION_KINDS else None
    return bsns_year, reprt_code, int(had_prefix), kind


def derive_filing(l1b_conn: sqlite3.Connection, layer1a_db_path: Path | str) -> int:
    """Rebuild ``l1b_dart_filing`` with only periodic reports.

    Non-periodic disclosures are intentionally omitted.  Correction prefixes
    are classified using the existing DART client helpers, preserving all four
    supported correction kinds.
    """
    with attached_layer1a(l1b_conn, layer1a_db_path), l1b_conn:
        rows = l1b_conn.execute(
            "SELECT rcept_no, corp_code, report_nm, rcept_dt FROM l1a.dart_filing"
        ).fetchall()
        l1b_conn.execute("DELETE FROM l1b_dart_filing")
        inserted = 0
        for row in rows:
            classified = _classify(row["report_nm"])
            if classified is None:
                continue
            if not row["rcept_no"] or not row["corp_code"]:
                raise ValueError(
                    f"periodic filing is missing required identity: "
                    f"rcept_no={row['rcept_no']!r}, corp_code={row['corp_code']!r}, "
                    f"report_nm={row['report_nm']!r}"
                )
            year, code, corrected, kind = classified
            l1b_conn.execute(
                """INSERT INTO l1b_dart_filing
                   (rcept_no, corp_code, bsns_year, reprt_code, rcept_date,
                    is_correction, correction_kind)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (row["rcept_no"], row["corp_code"], year, code,
                 _date_iso(row["rcept_dt"]), corrected, kind),
            )
            inserted += 1
        return inserted
