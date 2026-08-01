"""Rebuild layer1a.db from the raw KRX files already on disk. No API calls.

This is both the bulk loader and the proof that the raw files are a sufficient
archive: the database can be deleted and reconstructed from them at any time.
Each file is verified against what it just wrote as it goes - not as a
separate offline pass afterward.

    uv run python scripts/load_krx_from_raw.py [--limit N] [--fresh]
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mystock.config import Settings  # noqa: E402
from mystock.db.ingestion.krx import raw  # noqa: E402
from mystock.db.ingestion.krx.client import ENDPOINTS, params_for  # noqa: E402
from mystock.db.ingestion.krx.load import load_day, verify_day  # noqa: E402
from mystock.db.storage.connection import open_layer1a  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=None, help="load only N files")
    parser.add_argument(
        "--fresh", action="store_true", help="delete layer1a.db before loading"
    )
    args = parser.parse_args()

    settings = Settings()
    if args.fresh and settings.layer1a_db.exists():
        for suffix in ("", "-wal", "-shm"):
            candidate = settings.layer1a_db.with_name(settings.layer1a_db.name + suffix)
            candidate.unlink(missing_ok=True)
        print(f"deleted {settings.layer1a_db}")

    files = sorted(settings.krx_raw_dir.glob("*.json.gz"))
    if args.limit:
        files = files[: args.limit]
    print(f"{len(files)} raw files in {settings.krx_raw_dir}")

    conn = open_layer1a(settings.layer1a_db)
    started = time.monotonic()
    fetches = total_rows = empty = 0
    try:
        for index, path in enumerate(files, start=1):
            market, bas_dd = raw.market_and_date(path)
            rows = raw.read_rows(path)
            _, written = load_day(
                conn,
                market=market,  # type: ignore[arg-type]
                bas_dd=bas_dd,
                endpoint=ENDPOINTS[market],  # type: ignore[index]
                params=params_for(bas_dd),
                rows=rows,
                raw_file=path.relative_to(settings.data_root),
            )
            problems = verify_day(conn, market, bas_dd, rows)  # type: ignore[arg-type]
            if problems:
                raise RuntimeError(
                    f"{path.name}: DB does not match the file that just wrote it"
                    f" ({len(problems)} problems): {problems[:5]}"
                )
            fetches += 1
            total_rows += written
            empty += not rows
            if index % 500 == 0 or index == len(files):
                elapsed = time.monotonic() - started
                print(
                    f"  {index}/{len(files)} files, {total_rows:,} rows,"
                    f" {empty} empty, {elapsed:.0f}s"
                )
    finally:
        conn.close()

    print(f"\nfetch rows: {fetches}  quote rows: {total_rows:,}  empty days: {empty}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
