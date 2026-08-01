"""Load dart_financial_row from the fnlttSinglAcntAll.json files on disk.

No API calls. Every file gets its own fetch row (financials never upserts -
see layer1a.sql and load.py's module docstring), so this is a plain bulk
insert, not a resume/skip loop.

    uv run python scripts/load_dart_financials_from_raw.py [--limit N]
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mystock.config import Settings  # noqa: E402
from mystock.db.ingestion.dart import raw  # noqa: E402
from mystock.db.ingestion.dart.client import FINANCIAL_FIELDS, parse_envelope  # noqa: E402
from mystock.db.ingestion.dart.load import load_financials  # noqa: E402
from mystock.db.storage.connection import open_layer1a  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()

    settings = Settings()
    files = sorted((settings.dart_raw_dir / "financials").rglob("*.json.gz"))
    if args.limit:
        files = files[: args.limit]
    print(f"{len(files)} financials files under {settings.dart_raw_dir / 'financials'}")

    conn = open_layer1a(settings.layer1a_db)
    started = time.monotonic()
    files_loaded = rows_written = no_data = 0
    try:
        for index, path in enumerate(files, start=1):
            corp_code, bsns_year, reprt_code, fs_div, _rcept_no = raw.parse_financials_path(path)
            body = raw.read_gzip(path)
            status, message, rows = parse_envelope(body, FINANCIAL_FIELDS)
            _, written = load_financials(
                conn,
                corp_code=corp_code,
                bsns_year=bsns_year,
                reprt_code=reprt_code,
                fs_div=fs_div,
                rows=rows,
                api_status=status,
                api_message=message,
                raw_file=str(path.relative_to(settings.data_root)),
            )
            files_loaded += 1
            rows_written += written
            no_data += written == 0
            if index % 2000 == 0 or index == len(files):
                elapsed = time.monotonic() - started
                print(
                    f"  {index}/{len(files)} files, {rows_written:,} rows,"
                    f" {no_data} no-data, {elapsed:.0f}s"
                )
    finally:
        conn.close()
    print(f"\nfiles loaded: {files_loaded}  rows written: {rows_written:,}  no-data: {no_data}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
