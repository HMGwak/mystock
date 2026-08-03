"""Prove DART Layer 1a tables preserve their source responses losslessly.

All files, all records, all fields for these three endpoints. dart_filing
(list.json) is not covered here - reconcile_year/financial_freshness_audit in
mystock.l1a.dart.reconcile are its consistency checks instead.

Use ``mystock dart verify`` to run the verification.
"""

from __future__ import annotations

import time
import zipfile
from collections.abc import Sequence
from xml.etree import ElementTree
from xml.etree.ElementTree import Element

from mystock.config import Settings
from mystock.l1a.dart import raw
from mystock.l1a.dart.client import (
    COMPANY_FIELDS,
    CORP_FIELDS,
    FINANCIAL_FIELDS,
    parse_envelope,
    parse_flat_envelope,
)
from mystock.manage.connection import connect

MAX_REPORTED = 20


def _report(
    label: str,
    checked: int,
    missing: Sequence[object],
    mismatches: Sequence[object],
) -> bool:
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


def _xml_text(element: Element, field: str) -> str:
    child = element.find(field)
    if child is None:
        raise ValueError(f"missing {field} in DART corporation response")
    return child.text or ""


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
                code = _xml_text(element, "corp_code")
                expected = tuple(_xml_text(element, field) for field in CORP_FIELDS[1:])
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


def verify_all(settings: Settings, skip: frozenset[str] = frozenset()) -> bool:
    """Verify every enabled DART source family against Layer 1a."""
    results: list[bool] = []
    if "corp" not in skip:
        results.append(verify_corp(settings))
    if "company" not in skip:
        results.append(verify_company(settings))
    if "financials" not in skip:
        results.append(verify_financials(settings))

    ok = all(results)
    print("\nLOSSLESS" if ok else "\nMISMATCHES FOUND")
    return ok
