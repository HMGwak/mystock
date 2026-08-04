"""Raw DART response files on disk.

Same layout the previous implementation used, so the files already under
data/l1_raw/dart/ are readable without re-fetching:

  dart/corplist/corpCode_<yyyymmdd>.zip
  dart/company/<corp_code>.json.gz
  dart/financials/<corp_code>/<bsns_year>/<reprt_code>_<fs_div>[_<rcept_no>].json.gz
  dart/dividends/<corp_code>/<bsns_year>[_<rcept_no>].json.gz
"""

from __future__ import annotations

import gzip
import hashlib
import os
from datetime import date
from pathlib import Path


def corp_list_path(dart_raw_dir: Path, as_of: date) -> Path:
    return Path(dart_raw_dir) / "corplist" / f"corpCode_{as_of:%Y%m%d}.zip"


def company_path(dart_raw_dir: Path, corp_code: str) -> Path:
    return Path(dart_raw_dir) / "company" / f"{corp_code}.json.gz"


def filing_page_path(
    dart_raw_dir: Path, bgn_de: str, end_de: str, page_no: int, *, scope: str | None = None
) -> Path:
    """Path for one immutable ``list.json`` response page."""
    directory = Path(dart_raw_dir) / "filings"
    if scope is not None:
        directory /= scope
    return directory / f"{bgn_de}_{end_de}" / f"page_{page_no:05d}.json.gz"


def financials_path(
    dart_raw_dir: Path,
    corp_code: str,
    bsns_year: str,
    reprt_code: str,
    fs_div: str,
    rcept_no: str | None,
    *,
    body: bytes | None = None,
) -> Path:
    """Return an append-only financial raw path.

    Receipt is normally sufficient for the filename.  If an existing receipt
    file has different response bytes, retain both payloads by suffixing a
    deterministic content digest instead of overwriting the earlier source.
    """
    suffix = f"_{rcept_no}" if rcept_no else ""
    name = f"{reprt_code}_{fs_div}{suffix}.json.gz"
    path = Path(dart_raw_dir) / "financials" / corp_code / bsns_year / name
    if body is None or not path.exists() or read_gzip(path) == body:
        return path
    digest = hashlib.sha256(body).hexdigest()
    return path.with_name(path.name.removesuffix(".json.gz") + f"_{digest}.json.gz")


def dividends_path(
    dart_raw_dir: Path,
    corp_code: str,
    bsns_year: str,
    rcept_no: str | None,
    *,
    body: bytes | None = None,
) -> Path:
    """Append-only alotMatter raw path: dividends/<corp_code>/<year>[_<rcept_no>].json.gz

    Only reprt_code 11011 is collected, so the year alone names the file; a
    receipt suffix (and the same content-digest fallback as financials) keeps
    a corrected payload from overwriting the earlier preserved one.
    """
    suffix = f"_{rcept_no}" if rcept_no else ""
    name = f"{bsns_year}{suffix}.json.gz"
    path = Path(dart_raw_dir) / "dividends" / corp_code / name
    if body is None or not path.exists() or read_gzip(path) == body:
        return path
    digest = hashlib.sha256(body).hexdigest()
    return path.with_name(path.name.removesuffix(".json.gz") + f"_{digest}.json.gz")


def write_bytes(path: Path, body: bytes) -> Path:
    """Write raw bytes as-is (corpCode.xml ships already zipped)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(body)
    os.replace(tmp, path)
    return path


def write_gzip(path: Path, body: bytes) -> Path:
    """Append raw gzip bytes atomically; never replace an existing payload."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if read_gzip(path) == body:
            return path
        raise FileExistsError(f"refusing to overwrite preserved raw payload: {path}")
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(gzip.compress(body, compresslevel=9, mtime=0))
    os.replace(tmp, path)
    return path


def parse_financials_path(path: Path) -> tuple[str, str, str, str, str | None]:
    """Recover (corp_code, bsns_year, reprt_code, fs_div, rcept_no) from a path.

    Path shape: .../financials/<corp_code>/<bsns_year>/<reprt_code>_<fs_div>[_<rcept_no>].json.gz
    """
    path = Path(path)
    bsns_year = path.parent.name
    corp_code = path.parent.parent.name
    stem = path.name.removesuffix(".json.gz")
    parts = stem.split("_")
    reprt_code, fs_div = parts[0], parts[1]
    rcept_no = parts[2] if len(parts) > 2 else None
    return corp_code, bsns_year, reprt_code, fs_div, rcept_no


def parse_dividends_path(path: Path) -> tuple[str, str]:
    """Recover (corp_code, bsns_year) from a dividends raw path.

    Path shape: .../dividends/<corp_code>/<bsns_year>[_<rcept_no|digest>].json.gz
    """
    path = Path(path)
    corp_code = path.parent.name
    stem = path.name.removesuffix(".json.gz")
    return corp_code, stem.split("_")[0]


def read_bytes(path: Path) -> bytes:
    """corpCode.xml zips are stored identity (already compressed)."""
    return Path(path).read_bytes()


def read_gzip(path: Path) -> bytes:
    with gzip.open(path, "rb") as handle:
        return handle.read()
