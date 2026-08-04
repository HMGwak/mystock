"""DART dividend (alotMatter.json) collection: one call per (listed corp, year).

Simpler than the financials backfill by construction:
- only the annual report (reprt_code 11011) carries dividend allotment matters
- there is no CFS/OFS split to retry
So "already settled" is one question - does a fetch row already exist for
these exact params - and a 013 no-data outcome settles the combo just like a
000 does. A stopped run (quota, interrupt) is resumed by running the same
command again; settled combos are skipped for free.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from mystock.l1a.dart import raw as dart_raw
from mystock.l1a.dart.backfill import listed_corp_codes
from mystock.l1a.dart.client import (
    DartClient,
    DartQuotaExhausted,
    ReportCode,
    Row,
)
from mystock.l1a.dart.load import load_dividends, params_json

DIVIDEND_ENDPOINT = "alotMatter.json"
ANNUAL_REPORT_CODE: ReportCode = "11011"


def dividend_settled(
    conn: sqlite3.Connection,
    corp_code: str,
    bsns_year: str,
    reprt_code: str = ANNUAL_REPORT_CODE,
) -> bool:
    """True if a fetch ledger row already exists for this exact alotMatter call
    (any api_status - 013 no-data settles the combo too)."""
    row = conn.execute(
        "SELECT 1 FROM fetch WHERE source = 'dart' AND endpoint = ? AND params_json = ?"
        " LIMIT 1",
        (
            DIVIDEND_ENDPOINT,
            params_json(
                {
                    "corp_code": corp_code,
                    "bsns_year": bsns_year,
                    "reprt_code": reprt_code,
                }
            ),
        ),
    ).fetchone()
    return row is not None


@dataclass
class DividendCollectionResult:
    combos_checked: int = 0
    combos_skipped_settled: int = 0
    calls_made: int = 0
    corps_with_data: int = 0
    rows_loaded: int = 0
    quota_exhausted: bool = False


def collect_dividends(
    conn: sqlite3.Connection,
    client: DartClient,
    raw_dir: Path,  # settings.dart_raw_dir - NOT .../"dividends" (raw.dividends_path adds that)
    data_root: Path,
    *,
    bsns_year: str,
    reprt_code: ReportCode = ANNUAL_REPORT_CODE,
    max_calls: int | None = None,
    progress: Callable[[str], None] = print,
) -> DividendCollectionResult:
    result = DividendCollectionResult()

    for corp_code in listed_corp_codes(conn):
        result.combos_checked += 1
        if dividend_settled(conn, corp_code, bsns_year, reprt_code):
            result.combos_skipped_settled += 1
            continue

        if max_calls is not None and result.calls_made >= max_calls:
            progress(f"stopping: reached max_calls={max_calls}")
            return result
        try:
            envelope = client.fetch_dividends(corp_code, bsns_year, reprt_code)
        except DartQuotaExhausted:
            result.quota_exhausted = True
            progress("daily API quota exhausted - stopping (resumable tomorrow)")
            return result
        result.calls_made += 1

        path = dart_raw.dividends_path(
            raw_dir,
            corp_code,
            bsns_year,
            _first_rcept_no(envelope.rows),
            body=envelope.body,
        )
        dart_raw.write_gzip(path, envelope.body)
        _, written = load_dividends(
            conn,
            corp_code=corp_code,
            bsns_year=bsns_year,
            reprt_code=reprt_code,
            rows=envelope.rows,
            api_status=envelope.api_status,
            api_message=envelope.api_message,
            fetched_at=envelope.fetched_at,
            http_status=envelope.http_status,
            raw_file=str(path.relative_to(data_root)),
            resume_existing_raw=False,
        )
        if written:
            result.corps_with_data += 1
            result.rows_loaded += written

        if result.calls_made % 200 == 0:
            progress(
                f"  {result.combos_checked} corps checked,"
                f" {result.calls_made} calls, {result.corps_with_data} with dividend data"
            )

    return result


def _first_rcept_no(rows: list[Row]) -> str | None:
    return rows[0].get("rcept_no") if rows else None
