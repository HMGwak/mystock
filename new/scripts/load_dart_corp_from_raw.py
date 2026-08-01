"""Load dart_corp from the corpCode.xml zip(s) already on disk. No API calls.

    uv run python scripts/load_dart_corp_from_raw.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mystock.config import Settings  # noqa: E402
from mystock.db.ingestion.dart import raw  # noqa: E402
from mystock.db.ingestion.dart.client import parse_corp_list_zip  # noqa: E402
from mystock.db.ingestion.dart.load import load_corp_list  # noqa: E402
from mystock.db.storage.connection import open_layer1a  # noqa: E402


def main() -> int:
    settings = Settings()
    files = sorted((settings.dart_raw_dir / "corplist").glob("corpCode_*.zip"))
    print(f"{len(files)} corplist file(s) in {settings.dart_raw_dir / 'corplist'}")

    conn = open_layer1a(settings.layer1a_db)
    try:
        for path in files:
            as_of_str = path.stem.removeprefix("corpCode_")
            from datetime import date

            as_of = date(int(as_of_str[:4]), int(as_of_str[4:6]), int(as_of_str[6:8]))
            body = raw.read_bytes(path)
            entries = parse_corp_list_zip(body)
            fetch_id, changed = load_corp_list(
                conn,
                entries,
                as_of=as_of,
                raw_file=str(path.relative_to(settings.data_root)),
            )
            print(
                f"  {path.name}: {len(entries):,} entries parsed,"
                f" {changed:,} rows changed (fetch_id={fetch_id})"
            )
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
