"""Fill in missing DART financials for listed companies, most recent year first.

Resumable across days: rerun the same command, already-settled combinations
are skipped for free (see mystock.db.ingestion.dart.backfill docstring).

    uv run python scripts/backfill_dart_financials.py --year 2025 --max-calls 40
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mystock.config import Settings  # noqa: E402
from mystock.db.ingestion.dart.backfill import backfill_year  # noqa: E402
from mystock.db.ingestion.dart.client import DartClient  # noqa: E402
from mystock.db.storage.connection import open_layer1a  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--year", default="2025", help="bsns_year (default 2025)")
    parser.add_argument("--max-calls", type=int, default=None, help="cap API calls this run")
    parser.add_argument(
        "--report-codes", default="11011,11012,11013,11014", help="comma-separated"
    )
    args = parser.parse_args()

    settings = Settings()
    if settings.dart_api_key is None:
        print("DART_API_KEY가 설정되지 않았습니다 (.env).", file=sys.stderr)
        return 2

    report_codes = tuple(args.report_codes.split(","))
    conn = open_layer1a(settings.layer1a_db)
    try:
        with DartClient(settings.dart_api_key.get_secret_value()) as client:
            result = backfill_year(
                conn,
                client,
                settings.dart_raw_dir,  # financials_path() appends "financials/" itself
                settings.data_root,
                bsns_year=args.year,
                report_codes=report_codes,
                max_calls=args.max_calls,
            )
    finally:
        conn.close()

    print(
        f"\n{args.year}: {result.combos_checked} combos checked,"
        f" {result.combos_skipped_have_data} already had data,"
        f" {result.calls_made} API calls made,"
        f" {result.reports_filled} reports newly filled"
        f"{' (quota exhausted)' if result.quota_exhausted else ''}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
