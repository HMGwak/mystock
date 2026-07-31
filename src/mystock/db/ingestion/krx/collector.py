"""KRX daily backfill orchestration: fetch -> persist raw -> normalize.

Resume-safe: a (market, day) is done when its request_fingerprint exists in
l1a_raw_file (source='krx'); already-ingested days cost zero network calls.
Non-trading days return 0 rows and are persisted (so resume skips them).
Iteration is NEWEST-first (end -> start): fresh data lands first.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta

from mystock.config import Settings
from mystock.db.ingestion.krx.client import (
    MARKETS,
    KrxOpenApiClient,
    ingested_fingerprints,
    krx_file_path,
    persist_krx_fetch,
    request_fingerprint,
)
from mystock.db.ingestion.krx.normalize import normalize_krx_bydd


@dataclass(frozen=True)
class KrxBackfillResult:
    """Aggregate outcome of one backfill_bydd run."""

    fetched: int  # network calls made this run
    skipped: int  # (market, day) slots already ingested, zero network cost
    normalized_rows: int  # rows inserted or null-filled into l1b_price_daily


def backfill_bydd(
    conn: sqlite3.Connection,
    client: KrxOpenApiClient,
    settings: Settings,
    *,
    start: date,
    end: date,
    progress: Callable[[str], None] | None = print,
) -> KrxBackfillResult:
    """Backfill KOSPI+KOSDAQ daily sessions for ``start..end`` (inclusive).

    2 calls/day (KOSPI+KOSDAQ), sequential, newest day first. Resume model:
    dedup via ``request_fingerprint`` in l1a_raw_file - a rerun over an
    already-covered range makes zero network calls.
    """
    krx_dir = settings.l1_market_krx_openapi_dir
    known = ingested_fingerprints(conn)
    fetched = skipped = normalized_rows = 0

    def emit(message: str) -> None:
        if progress is not None:
            progress(message)

    day = end
    day_index = 0
    total_days = (end - start).days + 1
    while day >= start:
        day_index += 1
        for market in MARKETS:
            fingerprint = request_fingerprint(market, day)
            if fingerprint in known:
                skipped += 1
                continue
            fetch = client.fetch_bydd(market, day)
            raw_id = persist_krx_fetch(
                conn,
                fetch,
                file_path=krx_file_path(krx_dir, market, day),
                data_root=settings.data_root,
            )
            known.add(fingerprint)
            fetched += 1
            if fetch.rows:
                result = normalize_krx_bydd(conn, raw_id, day, fetch.rows)
                normalized_rows += result.inserted_rows + result.null_filled_rows
        if day_index % 50 == 0 or day == start:
            emit(
                f"krx {day.isoformat()} ({day_index}/{total_days} days):"
                f" {fetched} fetched, {skipped} skipped, {normalized_rows} rows"
            )
        day -= timedelta(days=1)

    return KrxBackfillResult(fetched=fetched, skipped=skipped, normalized_rows=normalized_rows)
