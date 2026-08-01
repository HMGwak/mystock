"""Load dart_company from the company.json files already on disk. No API calls.

    uv run python scripts/load_dart_company_from_raw.py [--limit N]
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mystock.config import Settings  # noqa: E402
from mystock.db.ingestion.dart import raw  # noqa: E402
from mystock.db.ingestion.dart.client import COMPANY_FIELDS, parse_flat_envelope  # noqa: E402
from mystock.db.ingestion.dart.load import load_company  # noqa: E402
from mystock.db.storage.connection import open_layer1a  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()

    settings = Settings()
    files = sorted((settings.dart_raw_dir / "company").glob("*.json.gz"))
    if args.limit:
        files = files[: args.limit]
    print(f"{len(files)} company files in {settings.dart_raw_dir / 'company'}")

    conn = open_layer1a(settings.layer1a_db)
    started = time.monotonic()
    loaded = 0
    try:
        for index, path in enumerate(files, start=1):
            corp_code = path.stem.removesuffix(".json")
            body = raw.read_gzip(path)
            status, message, row = parse_flat_envelope(body, COMPANY_FIELDS)
            load_company(
                conn,
                corp_code,
                row,
                as_of=date(2026, 7, 31),  # existing files predate the as_of convention
                api_status=status,
                api_message=message,
                raw_file=str(path.relative_to(settings.data_root)),
            )
            loaded += 1
            if index % 500 == 0 or index == len(files):
                elapsed = time.monotonic() - started
                print(f"  {index}/{len(files)} files, {elapsed:.0f}s")
    finally:
        conn.close()
    print(f"\nloaded {loaded} company profiles")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
