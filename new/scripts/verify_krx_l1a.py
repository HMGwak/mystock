"""Prove layer1a.db lost nothing: compare every raw file against every DB row.

Not a sample - all files, all records, all 15 fields. A single mismatch fails.

    uv run python scripts/verify_krx_l1a.py [--limit N]
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mystock.config import Settings  # noqa: E402
from mystock.db.ingestion.krx import raw  # noqa: E402
from mystock.db.ingestion.krx.client import FIELDS  # noqa: E402
from mystock.db.ingestion.krx.load import COLUMNS  # noqa: E402
from mystock.db.storage.connection import connect  # noqa: E402

MAX_REPORTED = 20


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()

    settings = Settings()
    files = sorted(settings.krx_raw_dir.glob("*.json.gz"))
    if args.limit:
        files = files[: args.limit]

    conn = connect(settings.layer1a_db)
    select = f"SELECT {', '.join(COLUMNS)} FROM krx_daily_quote WHERE bas_dd = ?"

    started = time.monotonic()
    files_checked = rows_checked = 0
    missing_rows: list[str] = []
    field_mismatches: list[str] = []
    extra_rows: list[str] = []
    missing_fetch: list[str] = []

    try:
        for index, path in enumerate(files, start=1):
            market, bas_dd = raw.market_and_date(path)
            ymd = f"{bas_dd:%Y%m%d}"
            file_rows = raw.read_rows(path)
            files_checked += 1

            fetch_row = conn.execute(
                "SELECT row_count FROM fetch WHERE source='krx' AND params_json = ?",
                (f'{{"basDd":"{ymd}"}}',),
            ).fetchone()
            if fetch_row is None:
                missing_fetch.append(f"{path.name}: no fetch row")

            # DB rows for this date, restricted to this file's market so KOSPI
            # and KOSDAQ files sharing a date are compared independently.
            db_rows = {
                row["isu_cd"]: row
                for row in conn.execute(select, (ymd,))
                if row["mkt_nm"] == market
            }

            seen: set[str] = set()
            for record in file_rows:
                rows_checked += 1
                isu = record["ISU_CD"]
                seen.add(isu)
                db_row = db_rows.get(isu)
                if db_row is None:
                    if len(missing_rows) < MAX_REPORTED:
                        missing_rows.append(f"{path.name}:{isu}")
                    continue
                for field, column in zip(FIELDS, COLUMNS, strict=True):
                    if record.get(field) != db_row[column]:
                        if len(field_mismatches) < MAX_REPORTED:
                            field_mismatches.append(
                                f"{path.name}:{isu}:{field}"
                                f" raw={record.get(field)!r} db={db_row[column]!r}"
                            )
            for isu in db_rows.keys() - seen:
                if len(extra_rows) < MAX_REPORTED:
                    extra_rows.append(f"{path.name}:{isu} in DB but not in raw")

            if index % 500 == 0 or index == len(files):
                elapsed = time.monotonic() - started
                print(
                    f"  {index}/{len(files)} files, {rows_checked:,} rows, {elapsed:.0f}s"
                )
    finally:
        conn.close()

    print(f"\nfiles checked : {files_checked:,}")
    print(f"rows checked  : {rows_checked:,}  x {len(FIELDS)} fields")
    print(f"missing fetch : {len(missing_fetch)}")
    print(f"rows missing  : {len(missing_rows)}")
    print(f"rows extra    : {len(extra_rows)}")
    print(f"field mismatch: {len(field_mismatches)}")

    for label, problems in (
        ("missing fetch", missing_fetch),
        ("missing rows", missing_rows),
        ("extra rows", extra_rows),
        ("field mismatches", field_mismatches),
    ):
        if problems:
            print(f"\n--- {label} (first {MAX_REPORTED}) ---")
            for problem in problems[:MAX_REPORTED]:
                print(f"  {problem}")

    ok = not (missing_fetch or missing_rows or extra_rows or field_mismatches)
    print("\nLOSSLESS" if ok else "\nMISMATCHES FOUND")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
