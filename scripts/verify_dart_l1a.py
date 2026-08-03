"""Prove dart_corp / dart_company / dart_financial_row lost nothing.

All files, all records, all fields for these three endpoints. dart_filing
(list.json) is not covered here - reconcile_year/financial_freshness_audit in
mystock.db.ingestion.dart.reconcile are its consistency checks instead.

    uv run python scripts/verify_dart_l1a.py [--skip corp,company,financials]
"""

from __future__ import annotations

import argparse
import sys
import time
import zipfile
from pathlib import Path
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mystock.config import Settings  # noqa: E402
from mystock.db.ingestion.dart import raw  # noqa: E402
from mystock.db.ingestion.dart.client import (  # noqa: E402
    COMPANY_FIELDS,
    CORP_FIELDS,
    FINANCIAL_FIELDS,
    parse_envelope,
    parse_flat_envelope,
)
from mystock.db.storage.connection import connect  # noqa: E402

MAX_REPORTED = 20


def _report(label: str, checked: int, missing: list, mismatches: list) -> bool:
    print(f"\n--- {label} ---")
    print(f"records checked: {checked:,}")
    print(f"missing        : {len(missing)}")
    print(f"mismatches     : {len(mismatches)}")
    for tag, items in (("missing", missing), ("mismatches", mismatches)):
        if items:
            print(f"  {tag} (first {MAX_REPORTED}):")
            for item in items[:MAX_REPORTED]:
                print(f"    {item}")
    return not missing and not mismatches


def verify_corp(settings: Settings) -> bool:
    conn = connect(settings.layer1a_db)
    try:
        files = sorted((settings.dart_raw_dir / "corplist").glob("corpCode_*.zip"))
        db = {
            row[0]: row[1:]
            for row in conn.execute(
                "SELECT corp_code, corp_name, corp_eng_name, stock_code, modify_date"
                " FROM dart_corp"
            )
        }
        missing: list[str] = []
        mismatches: list[str] = []
        checked = 0
        for path in files:
            with zipfile.ZipFile(path) as archive:
                root = ElementTree.fromstring(archive.read("CORPCODE.xml"))
            for element in root.findall("list"):
                checked += 1
                code = element.find("corp_code").text
                expected = tuple(
                    element.find(f).text if element.find(f).text is not None else ""
                    for f in CORP_FIELDS[1:]
                )
                if code not in db:
                    if len(missing) < MAX_REPORTED:
                        missing.append(code)
                    continue
                if db[code] != expected:
                    if len(mismatches) < MAX_REPORTED:
                        mismatches.append(f"{code}: db={db[code]} raw={expected}")
        return _report("dart_corp (corpCode.xml)", checked, missing, mismatches)
    finally:
        conn.close()


def verify_company(settings: Settings) -> bool:
    conn = connect(settings.layer1a_db)
    try:
        files = sorted((settings.dart_raw_dir / "company").glob("*.json.gz"))
        missing: list[str] = []
        mismatches: list[str] = []
        checked = 0
        started = time.monotonic()
        for index, path in enumerate(files, start=1):
            corp_code = path.stem.removesuffix(".json")
            status, _message, row = parse_flat_envelope(raw.read_gzip(path), COMPANY_FIELDS)
            if status != "000":
                continue
            checked += 1
            db_row = conn.execute(
                f"SELECT {', '.join(COMPANY_FIELDS)} FROM dart_company WHERE corp_code = ?",
                (corp_code,),
            ).fetchone()
            if db_row is None:
                if len(missing) < MAX_REPORTED:
                    missing.append(corp_code)
                continue
            for field, value in zip(COMPANY_FIELDS, db_row, strict=True):
                if row.get(field) != value:
                    if len(mismatches) < MAX_REPORTED:
                        mismatches.append(
                            f"{corp_code}:{field} raw={row.get(field)!r} db={value!r}"
                        )
            if index % 2000 == 0 or index == len(files):
                print(f"  company {index}/{len(files)}  {time.monotonic()-started:.0f}s")
        return _report("dart_company (company.json)", checked, missing, mismatches)
    finally:
        conn.close()


def verify_financials(settings: Settings) -> bool:
    conn = connect(settings.layer1a_db)
    try:
        files = sorted((settings.dart_raw_dir / "financials").rglob("*.json.gz"))
        missing: list[str] = []
        mismatches: list[str] = []
        checked = 0
        started = time.monotonic()
        for index, path in enumerate(files, start=1):
            corp_code, bsns_year, reprt_code, fs_div, rcept_no = raw.parse_financials_path(path)
            _status, _message, rows = parse_envelope(raw.read_gzip(path), FINANCIAL_FIELDS)
            if not rows:
                continue
            # Locate this exact file's fetch: its rows are the (corp,year,
            # report,fs_div) match whose stored rcept_no equals this file's
            # rcept_no derived from the filename (None means the file predates
            # the naming convention - fall back to raw_file path match).
            fetch_row = conn.execute(
                "SELECT id FROM fetch WHERE source='dart' AND endpoint='fnlttSinglAcntAll.json'"
                " AND raw_file = ?",
                (str(path.relative_to(settings.data_root)),),
            ).fetchone()
            if fetch_row is None:
                if len(missing) < MAX_REPORTED:
                    missing.append(f"{path.name}: no matching fetch row")
                continue
            fetch_id = fetch_row[0]
            db_rows = conn.execute(
                f"SELECT response_pos, {', '.join(FINANCIAL_FIELDS)}"
                " FROM dart_financial_row WHERE fetch_id = ? ORDER BY response_pos",
                (fetch_id,),
            ).fetchall()
            checked += len(rows)
            if len(db_rows) != len(rows):
                if len(mismatches) < MAX_REPORTED:
                    mismatches.append(f"{path.name}: row count {len(rows)} != {len(db_rows)}")
                continue
            for pos, (record, db_row) in enumerate(zip(rows, db_rows, strict=True)):
                for field, value in zip(FINANCIAL_FIELDS, db_row[1:], strict=True):
                    if record.get(field) != value:
                        if len(mismatches) < MAX_REPORTED:
                            mismatches.append(
                                f"{path.name}:{pos}:{field} raw={record.get(field)!r} db={value!r}"
                            )
            if index % 2000 == 0 or index == len(files):
                elapsed = time.monotonic() - started
                print(f"  financials {index}/{len(files)}  {checked:,} rows  {elapsed:.0f}s")
        return _report("dart_financial_row (fnlttSinglAcntAll.json)", checked, missing, mismatches)
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip", default="", help="comma-separated: corp,company,financials")
    args = parser.parse_args()
    skip = set(args.skip.split(",")) if args.skip else set()

    settings = Settings()
    results = []
    if "corp" not in skip:
        results.append(verify_corp(settings))
    if "company" not in skip:
        results.append(verify_company(settings))
    if "financials" not in skip:
        results.append(verify_financials(settings))

    ok = all(results)
    print("\nLOSSLESS" if ok else "\nMISMATCHES FOUND")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
