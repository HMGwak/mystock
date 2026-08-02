"""DART financials backfill: fill in (listed company, bsns_year, reprt_code)
combinations not yet in dart_financial_row.

Resumable by design - no separate progress file needed:
- "already have this report" = a data row already exists in dart_financial_row
- "already tried this fs_div" = a fetch row already exists for that exact
  (corp_code, bsns_year, reprt_code, fs_div)
A run that stops (quota exhausted, interrupted) can simply be rerun; already-
settled combinations are skipped for free, so spreading a large backfill
across several days is just "run the same command again tomorrow".

CFS/OFS policy (see .omo/drafts/research/opendart-api.md): try CFS first;
only fall back to OFS when CFS comes back with no data (013). A report is
never a CFS/OFS mix.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from mystock.db.ingestion.dart import raw as dart_raw
from mystock.db.ingestion.dart.client import (
    DartClient,
    DartQuotaExhausted,
    FsDiv,
    ReportCode,
    Row,
)
from mystock.db.ingestion.dart.load import load_financials
from mystock.db.ingestion.dart.reconcile import FinancialFreshnessFinding

REPORT_CODES: tuple[ReportCode, ...] = ("11011", "11012", "11013", "11014")


def listed_corp_codes(conn: sqlite3.Connection) -> list[str]:
    """Companies with a real stock_code, ordered for deterministic resume."""
    return [
        row[0]
        for row in conn.execute(
            "SELECT corp_code FROM dart_corp"
            " WHERE stock_code IS NOT NULL AND trim(stock_code) != ''"
            " ORDER BY corp_code"
        )
    ]


def has_report(conn: sqlite3.Connection, corp_code: str, bsns_year: str, reprt_code: str) -> bool:
    """True if real data already exists for this report (either fs_div)."""
    row = conn.execute(
        "SELECT 1 FROM dart_financial_row"
        " WHERE corp_code = ? AND bsns_year = ? AND reprt_code = ? LIMIT 1",
        (corp_code, bsns_year, reprt_code),
    ).fetchone()
    return row is not None


def attempted_fs_divs(
    conn: sqlite3.Connection, corp_code: str, bsns_year: str, reprt_code: str
) -> set[str]:
    """fs_div values already tried via a live call for this report identity."""
    rows = conn.execute(
        "SELECT params_json FROM fetch"
        " WHERE source = 'dart' AND endpoint = 'fnlttSinglAcntAll.json'",
    ).fetchall()
    out: set[str] = set()
    for (params_text,) in rows:
        params = json.loads(params_text)
        if (
            params.get("corp_code") == corp_code
            and params.get("bsns_year") == bsns_year
            and params.get("reprt_code") == reprt_code
        ):
            out.add(params["fs_div"])
    return out


@dataclass
class BackfillResult:
    combos_checked: int = 0
    combos_skipped_have_data: int = 0
    calls_made: int = 0
    reports_filled: int = 0
    quota_exhausted: bool = False


def backfill_year(
    conn: sqlite3.Connection,
    client: DartClient,
    raw_dir: Path,  # settings.dart_raw_dir - NOT .../"financials" (raw.financials_path adds that)
    data_root: Path,
    *,
    bsns_year: str,
    report_codes: tuple[ReportCode, ...] = REPORT_CODES,
    max_calls: int | None = None,
    progress: Callable[[str], None] = print,
) -> BackfillResult:
    result = BackfillResult()
    corp_codes = listed_corp_codes(conn)

    for corp_code in corp_codes:
        for reprt_code in report_codes:
            result.combos_checked += 1
            if has_report(conn, corp_code, bsns_year, reprt_code):
                result.combos_skipped_have_data += 1
                continue

            tried = attempted_fs_divs(conn, corp_code, bsns_year, reprt_code)
            # Try CFS, and fall back to OFS in the SAME run when CFS comes
            # back empty - not across separate invocations. Skip whichever
            # side a prior (interrupted) run already settled.
            candidates: list[FsDiv] = [fs_div for fs_div in ("CFS", "OFS") if fs_div not in tried]

            for fs_div in candidates:
                if max_calls is not None and result.calls_made >= max_calls:
                    progress(f"stopping: reached max_calls={max_calls}")
                    return result
                try:
                    envelope = client.fetch_financials(corp_code, bsns_year, reprt_code, fs_div)
                except DartQuotaExhausted:
                    result.quota_exhausted = True
                    progress("daily API quota exhausted - stopping (resumable tomorrow)")
                    return result
                result.calls_made += 1

                path = dart_raw.financials_path(
                    raw_dir,
                    corp_code,
                    bsns_year,
                    reprt_code,
                    fs_div,
                    _first_rcept_no(envelope.rows),
                    body=envelope.body,
                )
                dart_raw.write_gzip(path, envelope.body)
                _, written = load_financials(
                    conn,
                    corp_code=corp_code,
                    bsns_year=bsns_year,
                    reprt_code=reprt_code,
                    fs_div=fs_div,
                    rows=envelope.rows,
                    api_status=envelope.api_status,
                    api_message=envelope.api_message,
                    fetched_at=envelope.fetched_at,
                    http_status=envelope.http_status,
                    raw_file=str(path.relative_to(data_root)),
                    resume_existing_raw=False,
                )
                if written:
                    result.reports_filled += 1
                    break  # CFS worked; don't also try OFS
                # CFS had no data -> loop continues to OFS if it's next

            if result.calls_made % 200 == 0 and result.calls_made:
                progress(
                    f"  {result.combos_checked} combos checked,"
                    f" {result.calls_made} calls, {result.reports_filled} reports filled"
                )

    return result


def _first_rcept_no(rows: list[Row]) -> str | None:
    return rows[0].get("rcept_no") if rows else None


def refetch_stale(
    conn: sqlite3.Connection,
    client: DartClient,
    raw_dir: Path,
    data_root: Path,
    *,
    stale: tuple[FinancialFreshnessFinding, ...],
    max_calls: int | None = None,
    progress: Callable[[str], None] = print,
) -> BackfillResult:
    """Re-fetch financials for payloads ``financial_freshness_audit`` blocked.

    Deliberately bypasses ``has_report``/``attempted_fs_divs``. The caller
    passes explicit L1a payload-proof findings, so a later filing correction
    alone never spends API quota or moves a financial head.
    """
    result = BackfillResult()
    for item in stale:
        corp_code, bsns_year, reprt_code = item.corp_code, item.bsns_year, item.reprt_code
        result.combos_checked += 1
        for fs_div in (item.fs_div,):
            if max_calls is not None and result.calls_made >= max_calls:
                progress(f"stopping: reached max_calls={max_calls}")
                return result
            try:
                envelope = client.fetch_financials(
                    corp_code,
                    bsns_year,
                    cast(ReportCode, reprt_code),
                    cast(FsDiv, fs_div),
                )
            except DartQuotaExhausted:
                result.quota_exhausted = True
                progress("daily API quota exhausted - stopping (resumable tomorrow)")
                return result
            result.calls_made += 1

            path = dart_raw.financials_path(
                raw_dir,
                corp_code,
                bsns_year,
                reprt_code,
                fs_div,
                _first_rcept_no(envelope.rows),
                body=envelope.body,
            )
            dart_raw.write_gzip(path, envelope.body)
            _, written = load_financials(
                conn,
                corp_code=corp_code,
                bsns_year=bsns_year,
                reprt_code=reprt_code,
                fs_div=fs_div,
                rows=envelope.rows,
                api_status=envelope.api_status,
                api_message=envelope.api_message,
                fetched_at=envelope.fetched_at,
                http_status=envelope.http_status,
                raw_file=str(path.relative_to(data_root)),
                resume_existing_raw=False,
            )
            if written:
                result.reports_filled += 1
                break  # CFS worked; don't also try OFS

    return result
