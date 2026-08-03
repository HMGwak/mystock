"""Collect paginated DART ``list.json`` responses into Layer 1a."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

from mystock.db.ingestion.dart import raw as dart_raw
from mystock.db.ingestion.dart.client import DartClient, DartQuotaExhausted
from mystock.db.ingestion.dart.load import load_filing_page

PAGE_COUNT = 100


@dataclass
class FilingCollectionResult:
    windows: int = 0
    calls_made: int = 0
    pages_loaded: int = 0
    filings_inserted: int = 0
    quota_exhausted: bool = False
    next_window_index: int | None = None
    next_page_no: int | None = None
    complete: bool = False


def _preserved_raw_path(
    raw_dir: Path, bgn_de: str, end_de: str, page_no: int, *, scope: str | None = None
) -> Path:
    """Return a never-before-used path for one response capture.

    ``list.json`` is mutable: a later request for the same page can contain a
    newly issued correction.  Keep the original gzip untouched and put every
    subsequent capture beside it.  The deterministic first path remains
    convenient for humans and existing reload tooling.
    """
    first = dart_raw.filing_page_path(raw_dir, bgn_de, end_de, page_no, scope=scope)
    if not first.exists():
        return first
    stem = first.name.removesuffix(".json.gz")
    index = 1
    while True:
        candidate = first.with_name(f"{stem}_refetch_{index}.json.gz")
        if not candidate.exists():
            return candidate
        index += 1


def three_month_windows(start: date, end: date) -> list[tuple[date, date]]:
    """Split an inclusive range into calendar windows no longer than 3 months."""
    if end < start:
        raise ValueError("end must not precede start")
    windows: list[tuple[date, date]] = []
    cursor = start
    while cursor <= end:
        month_after = cursor.month + 3
        year = cursor.year + (month_after - 1) // 12
        month = (month_after - 1) % 12 + 1
        next_start = date(year, month, 1)
        window_end = min(end, date.fromordinal(next_start.toordinal() - 1))
        windows.append((cursor, window_end))
        cursor = date.fromordinal(window_end.toordinal() + 1)
    return windows


def collect_filings(
    conn: sqlite3.Connection,
    client: DartClient,
    raw_dir: Path,
    data_root: Path,
    *,
    start: date,
    end: date,
    max_calls: int | None = None,
    resume_from: tuple[int, int] | None = None,
    pblntf_ty: Literal["A"] | None = None,
    progress=print,
) -> FilingCollectionResult:
    """Fetch and preserve every page in a date range.

    ``resume_from`` is a zero-based ``(window_index, page_no)`` cursor. It is
    returned when a call cap or vendor quota interrupts the run.
    """
    result = FilingCollectionResult()
    windows = three_month_windows(start, end)
    start_window = resume_from[0] if resume_from is not None else 0
    start_page = resume_from[1] if resume_from is not None else 1
    if start_window < 0 or start_window > len(windows):
        raise ValueError("resume window index is outside the requested range")
    if start_page < 1:
        raise ValueError("resume page must be >= 1")

    for window_index, (window_start, window_end) in enumerate(windows):
        if window_index < start_window:
            continue
        bgn_de, end_de = f"{window_start:%Y%m%d}", f"{window_end:%Y%m%d}"
        page_no = start_page if window_index == start_window else 1
        # Absolute count within the requested range, so a resumed result can
        # be combined with the preceding key without double counting.
        result.windows = window_index + 1
        while True:
            if max_calls is not None and result.calls_made >= max_calls:
                result.next_window_index = window_index
                result.next_page_no = page_no
                return result
            try:
                envelope = client.fetch_filing_list(
                    bgn_de=bgn_de,
                    end_de=end_de,
                    page_no=page_no,
                    page_count=PAGE_COUNT,
                    pblntf_ty=pblntf_ty,
                )
            except DartQuotaExhausted:
                # The request reached DART and consumed a call even though no
                # envelope is returned to the caller.
                result.calls_made += 1
                result.quota_exhausted = True
                result.next_window_index = window_index
                result.next_page_no = page_no
                return result
            result.calls_made += 1
            path = _preserved_raw_path(
                raw_dir, bgn_de, end_de, page_no, scope="regular" if pblntf_ty == "A" else None
            )
            dart_raw.write_gzip(path, envelope.body)
            _, inserted = load_filing_page(
                conn,
                envelope.rows,
                bgn_de=bgn_de,
                end_de=end_de,
                page_no=page_no,
                page_count=PAGE_COUNT,
                corp_code=None,
                last_reprt_at=None,
                pblntf_ty=pblntf_ty,
                api_status=envelope.api_status,
                api_message=envelope.api_message,
                fetched_at=envelope.fetched_at,
                http_status=envelope.http_status,
                raw_file=str(path.relative_to(data_root)),
            )
            result.pages_loaded += 1
            result.filings_inserted += inserted
            if not envelope.rows:
                break
            if envelope.total_page is not None:
                if page_no >= envelope.total_page:
                    break
            elif len(envelope.rows) < PAGE_COUNT:
                break
            page_no += 1
        progress(f"  {bgn_de}~{end_de}: {page_no} page(s)")
        start_page = 1
    result.complete = True
    return result
