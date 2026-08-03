"""Raw response files on disk.

The response bytes are gzipped to
``<krx_raw_dir>/<MARKET>_<yyyymmdd>.json.gz`` - the same layout the previous
implementation used, so the 7,730 files already on disk are readable by this
code without re-fetching anything.

These files are the real archive: layer1a.db can be dropped and rebuilt from
them at any time, which is what makes it safe to change the L1a schema.
"""

from __future__ import annotations

import gzip
import json
import os
from datetime import date
from pathlib import Path

from mystock.db.ingestion.krx.client import Market, Row, parse_rows


def raw_path(krx_raw_dir: Path, market: Market, bas_dd: date) -> Path:
    """Path rule: <krx_raw_dir>/<MARKET>_<yyyymmdd>.json.gz."""
    return Path(krx_raw_dir) / f"{market}_{bas_dd:%Y%m%d}.json.gz"


def market_and_date(path: Path) -> tuple[str, date]:
    """Recover (market, trading day) from a raw filename."""
    stem = Path(path).name.removesuffix(".json.gz")
    market, _, ymd = stem.partition("_")
    return market, date(int(ymd[:4]), int(ymd[4:6]), int(ymd[6:8]))


def write(path: Path, body: bytes) -> Path:
    """Gzip ``body`` to ``path`` atomically (temp file + rename)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    # mtime=0 keeps the gzip byte-identical for identical input.
    tmp.write_bytes(gzip.compress(body, compresslevel=9, mtime=0))
    os.replace(tmp, path)
    return path


def read_bytes(path: Path) -> bytes:
    """Decompress a stored raw file back to the original response bytes."""
    with gzip.open(path, "rb") as handle:
        return handle.read()


def read_rows(path: Path) -> list[Row]:
    """Parsed OutBlock_1 records from a stored raw file."""
    return parse_rows(read_bytes(path))


def read_payload(path: Path) -> dict[str, object]:
    """The whole decoded JSON object from a stored raw file."""
    return json.loads(read_bytes(path))
