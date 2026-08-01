"""Fill in missing DART financials for listed companies, most recent year first.

Resumable across days: rerun the same command, already-settled combinations
are skipped for free (see mystock.db.ingestion.dart.backfill docstring).

Falls back from DART_API_KEY to DART_API_KEY_2 (if set) the moment the first
key reports its daily quota exhausted (020) - already-settled combos from the
first key's run are skipped for free on the second, same resume mechanism
that makes this resumable across days.

    uv run python scripts/backfill_dart_financials.py --year 2025 --max-calls 40
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mystock.config import Settings  # noqa: E402
from mystock.db.ingestion.dart.backfill import BackfillResult, backfill_year  # noqa: E402
from mystock.db.ingestion.dart.client import DartClient  # noqa: E402
from mystock.db.storage.connection import open_layer1a  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--year", default="2025", help="bsns_year (default 2025)")
    parser.add_argument(
        "--max-calls", type=int, default=None, help="cap TOTAL API calls this run (all keys)"
    )
    parser.add_argument(
        "--report-codes", default="11011,11012,11013,11014", help="comma-separated"
    )
    args = parser.parse_args()

    settings = Settings()
    keys = [k for k in (settings.dart_api_key, settings.dart_api_key_2) if k is not None]
    if not keys:
        print("DART_API_KEY가 설정되지 않았습니다 (.env).", file=sys.stderr)
        return 2

    report_codes = tuple(args.report_codes.split(","))
    conn = open_layer1a(settings.layer1a_db)
    combined = BackfillResult()
    try:
        for key_index, key in enumerate(keys, start=1):
            remaining = None if args.max_calls is None else args.max_calls - combined.calls_made
            if remaining is not None and remaining <= 0:
                break
            with DartClient(key.get_secret_value()) as client:
                result = backfill_year(
                    conn,
                    client,
                    settings.dart_raw_dir,  # financials_path() appends "financials/" itself
                    settings.data_root,
                    bsns_year=args.year,
                    report_codes=report_codes,
                    max_calls=remaining,
                )
            combined.combos_checked = max(combined.combos_checked, result.combos_checked)
            combined.combos_skipped_have_data = result.combos_skipped_have_data
            combined.calls_made += result.calls_made
            combined.reports_filled += result.reports_filled
            if not result.quota_exhausted:
                combined.quota_exhausted = False
                break  # finished the year, or hit max_calls - no need for the next key
            combined.quota_exhausted = True
            if key_index < len(keys):
                print(f"  key {key_index} quota exhausted, switching to key {key_index + 1}")
    finally:
        conn.close()

    print(
        f"\n{args.year}: {combined.combos_checked} combos checked,"
        f" {combined.combos_skipped_have_data} already had data,"
        f" {combined.calls_made} API calls made,"
        f" {combined.reports_filled} reports newly filled"
        f"{' (all configured keys exhausted)' if combined.quota_exhausted else ''}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
