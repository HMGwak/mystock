"""KRX daily-quote update logic - imported by cli_update_krx.py.

Two operations:

- ``update``: the routine path. Starts from the last date already loaded in
  krx_daily_quote (inclusive - see why below) and walks forward, day by day,
  through today, fetching both markets live and loading each response.

- ``replace_range``: re-fetch and overwrite an explicit [start, end] window
  live. Wired to the CLI's option 2 but intentionally inert by default (see
  ``_REPLACE_ENABLED``) - a live re-fetch over an arbitrary date range is
  destructive enough (can be thousands of calls, overwrites already-verified
  data) that it must never fire from someone absent-mindedly picking "2".

Why ``update``'s start date is INCLUSIVE, not last+1: if a previous run died
mid-day (e.g. KOSPI written, KOSDAQ not reached yet), that date is not fully
loaded even though MAX(bas_dd) already shows it. Redoing it is a safe no-op
- load_day upserts on (bas_dd, isu_cd) - so starting from that date instead
of the next one closes the gap for free instead of silently skipping it.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from mystock.db.ingestion.krx import raw
from mystock.db.ingestion.krx.client import MARKETS, KrxClient
from mystock.db.ingestion.krx.load import load_day, verify_day

# Flip to True to let option 2 actually run. Left off on purpose - see
# replace_range's docstring.
_REPLACE_ENABLED = False


def last_loaded_date(conn) -> date | None:
    """MAX(bas_dd) already in krx_daily_quote, or None for an empty database."""
    row = conn.execute("SELECT MAX(bas_dd) AS bas_dd FROM krx_daily_quote").fetchone()
    text = row["bas_dd"] if row else None
    if text is None:
        return None
    return date(int(text[:4]), int(text[4:6]), int(text[6:8]))


def _fetch_and_load_day(conn, client: KrxClient, raw_dir: Path, data_root: Path, day: date) -> int:
    """One trading day, both markets. Returns rows written (0 on a holiday)."""
    written = 0
    for market in MARKETS:
        response = client.fetch_day(market, day)
        path = raw.raw_path(raw_dir, market, day)
        raw.write(path, response.body)
        _, rows_written = load_day(
            conn,
            market=market,
            bas_dd=day,
            endpoint=response.endpoint,
            params=response.params,
            rows=response.rows,
            fetched_at=response.fetched_at,
            http_status=response.http_status,
            raw_file=path.relative_to(data_root),
        )
        # Verify right here, against the response we just wrote - no separate
        # offline diff pass needed.
        problems = verify_day(conn, market, day, response.rows)
        if problems:
            raise RuntimeError(
                f"{market} {day}: DB does not match the fetch that just wrote it"
                f" ({len(problems)} problems): {problems[:5]}"
            )
        written += rows_written
    return written


def update(conn, client: KrxClient, raw_dir: Path, data_root: Path, *, progress=print) -> None:
    """Fetch/load every day from the last loaded date (inclusive) through today."""
    today = date.today()
    start = last_loaded_date(conn)
    if start is None:
        progress("krx_daily_quote is empty - nothing to resume from, doing nothing.")
        progress(
            "(for a from-scratch load, flip _REPLACE_ENABLED and call"
            " replace_range with a wide date range.)"
        )
        return

    cursor = start
    days = fetches = total_rows = 0
    while cursor <= today:
        written = _fetch_and_load_day(conn, client, raw_dir, data_root, cursor)
        days += 1
        fetches += len(MARKETS)
        total_rows += written
        progress(f"  {cursor}: {written} rows" + (" (no trading)" if written == 0 else ""))
        cursor += timedelta(days=1)

    progress(f"\n{days} days, {fetches} fetches, {total_rows:,} rows written")


def replace_range(
    conn,
    client: KrxClient,
    raw_dir: Path,
    data_root: Path,
    start: date,
    end: date,
    *,
    progress=print,
) -> None:
    """Re-fetch and overwrite every day in [start, end] (inclusive), live.

    Currently disabled (_REPLACE_ENABLED = False) - prints a message and
    returns without making any API calls. The loop below is real, working
    code, just not reachable until that flag is flipped on purpose.
    """
    if not _REPLACE_ENABLED:
        progress("옵션 2(기간 값 대체)는 현재 비활성화되어 있습니다 - 코드만 준비된 상태입니다.")
        return

    cursor = start
    days = fetches = total_rows = 0
    while cursor <= end:
        written = _fetch_and_load_day(conn, client, raw_dir, data_root, cursor)
        days += 1
        fetches += len(MARKETS)
        total_rows += written
        progress(f"  {cursor}: {written} rows" + (" (no trading)" if written == 0 else ""))
        cursor += timedelta(days=1)

    progress(f"\n{days} days, {fetches} fetches, {total_rows:,} rows written")
