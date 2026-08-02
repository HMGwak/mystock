"""Deterministic L2a runner: L1b snapshot -> TEMP staging -> atomic publish."""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from datetime import UTC, datetime
from typing import Any

from mystock.db.storage.connection import open_layer1b, open_layer2a
from mystock.l2a.fingerprint import fingerprint, row_dict
from mystock.l2a.probe import probe_indicator
from mystock.l2a.publisher import publish_staged, record_failed_run
from mystock.l2a.registry import REGISTRY, REGISTRY_VERSION, registry_fingerprint
from mystock.l2a.result import CalculationResult
from mystock.l2a.staging import clear_staging, create_staging


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _schema_fingerprint(conn: sqlite3.Connection) -> str:
    rows = conn.execute(
        "SELECT name, sql FROM sqlite_master "
        "WHERE type IN ('table','index') AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return fingerprint([(row["name"], row["sql"]) for row in rows])


def _report_keys(conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
    rows = conn.execute(
        """SELECT DISTINCT corp_code, bsns_year, reprt_code FROM (
           SELECT corp_code, bsns_year, reprt_code FROM l1b_dart_fs_bs
           UNION ALL SELECT corp_code, bsns_year, reprt_code FROM l1b_dart_fs_is
           UNION ALL SELECT corp_code, bsns_year, reprt_code FROM l1b_dart_fs_cf
        ) ORDER BY corp_code, bsns_year, reprt_code"""
    ).fetchall()
    return [(str(row[0]), str(row[1]), str(row[2])) for row in rows]


def _input_evidence(
    conn: sqlite3.Connection, key: tuple[str, str, str]
) -> tuple[list[dict[str, Any]], str]:
    corp, year, report = key
    refs: list[dict[str, Any]] = []
    for table in ("l1b_dart_fs_bs", "l1b_dart_fs_is", "l1b_dart_fs_cf"):
        row = conn.execute(
            f"SELECT * FROM {table} WHERE corp_code=? AND bsns_year=? AND reprt_code=?",
            key,
        ).fetchone()
        if row is not None:
            data = row_dict(row)
            refs.append(
                {
                    "table": table,
                    "row": data,
                }
            )
    provenance = conn.execute(
        "SELECT * FROM l1b_dart_financial_provenance "
        "WHERE corp_code=? AND bsns_year=? AND reprt_code=? ORDER BY fs_div",
        key,
    ).fetchall()
    refs.extend(
        {"table": "l1b_dart_financial_provenance", "key": row_dict(row)} for row in provenance
    )
    calendar = conn.execute(
        "SELECT * FROM l1b_dart_fiscal_calendar WHERE corp_code=? AND bsns_year=?", (corp, year)
    ).fetchone()
    if calendar is not None:
        refs.append({"table": "l1b_dart_fiscal_calendar", "key": row_dict(calendar)})
    meta = conn.execute("SELECT key, value FROM meta_l1b ORDER BY key").fetchall()
    refs.extend({"table": "meta_l1b", "key": row_dict(row)} for row in meta)
    return refs, fingerprint(refs)


def _conn_file(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("PRAGMA database_list").fetchone()
    if row is None or not row[2]:
        return None
    return os.path.realpath(str(row[2]))


def _assert_separate_databases(
    l1b: sqlite3.Connection | str, l2a: sqlite3.Connection | str
) -> None:
    if isinstance(l1b, sqlite3.Connection) and isinstance(l2a, sqlite3.Connection):
        if l1b is l2a or (_conn_file(l1b) and _conn_file(l1b) == _conn_file(l2a)):
            raise ValueError("L1b and L2a must use separate database files")
        return
    l1b_path = (
        os.path.realpath(os.fspath(l1b))
        if not isinstance(l1b, sqlite3.Connection)
        else _conn_file(l1b)
    )
    l2a_path = (
        os.path.realpath(os.fspath(l2a))
        if not isinstance(l2a, sqlite3.Connection)
        else _conn_file(l2a)
    )
    if l1b_path and l2a_path and l1b_path == l2a_path:
        raise ValueError("L1b and L2a must use separate database files")


def _stage_probe(
    conn_l1b: sqlite3.Connection,
    conn_l2a: sqlite3.Connection,
    key: tuple[str, str, str],
    refs: list[dict[str, Any]],
    input_fp: str,
) -> None:
    corp, year, report = key
    refs_json = json.dumps(refs, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    provenance_json = refs_json
    for indicator_code in REGISTRY:
        result = probe_indicator(
            conn_l1b,
            indicator_code=indicator_code,
            corp_code=corp,
            bsns_year=year,
            reprt_code=report,
        )
        if result.eligibility != "eligible":
            conn_l2a.execute(
                """INSERT INTO temp.l2_stage_blocked
                (corp_code, bsns_year, reprt_code, indicator_code, eligibility, reason_code,
                 evidence_json, input_refs_json, input_fingerprint)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    corp,
                    year,
                    report,
                    indicator_code,
                    result.eligibility,
                    result.reason_code or "blocked",
                    json.dumps({"reason_code": result.reason_code}, sort_keys=True),
                    refs_json,
                    input_fp,
                ),
            )
            continue
        basis = result.basis or ("annual" if report == "11011" else "quarter")
        calc = CalculationResult(
            indicator_code,
            corp,
            year,
            report,
            basis,
            result.value,
            result.status or "missing",
            result.reason_code,
        )
        conn_l2a.execute(
            """INSERT INTO temp.l2_stage_value
            (corp_code, bsns_year, reprt_code, indicator_code, basis, value_text, status,
             reason_code, input_refs_json, input_fingerprint, provenance_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                corp,
                year,
                report,
                indicator_code,
                basis,
                calc.value_text,
                calc.status,
                calc.reason_code,
                refs_json,
                input_fp,
                provenance_json,
            ),
        )


def run_layer2a(
    l1b: sqlite3.Connection | str,
    l2a: sqlite3.Connection | str,
) -> str:
    """Run all registered indicators and return the immutable run id.

    ``l1b`` is held in a read transaction while the snapshot is selected and
    calculated.  It is never written; all publication occurs in ``l2a``.
    """
    own_l1b = not isinstance(l1b, sqlite3.Connection)
    own_l2a = not isinstance(l2a, sqlite3.Connection)
    _assert_separate_databases(l1b, l2a)
    conn_l1b = open_layer1b(l1b) if own_l1b else l1b
    conn_l2a = open_layer2a(l2a) if own_l2a else l2a
    run_id = uuid.uuid4().hex
    started = _now()
    schema_fp = _schema_fingerprint(conn_l1b)
    input_fp = ""
    input_rows = 0
    try:
        conn_l1b.execute("BEGIN")
        keys = _report_keys(conn_l1b)
        all_refs: list[dict[str, Any]] = []
        create_staging(conn_l2a)
        for key in keys:
            refs, key_fp = _input_evidence(conn_l1b, key)
            all_refs.extend(refs)
            input_rows += len(refs)
            _stage_probe(conn_l1b, conn_l2a, key, refs, key_fp)
        input_fp = fingerprint(all_refs)
        conn_l1b.rollback()
        # End the TEMP-table population transaction.  Publication itself then
        # starts the one and only BEGIN IMMEDIATE transaction for durable rows.
        conn_l2a.commit()
        publish_staged(
            conn_l2a,
            run_id=run_id,
            formula_registry_version=REGISTRY_VERSION,
            l1b_schema_fingerprint=schema_fp,
            selected_input_fingerprint=input_fp,
            selected_input_row_count=input_rows,
            metadata={"registry_fingerprint": registry_fingerprint(), "report_count": len(keys)},
        )
        clear_staging(conn_l2a)
        return run_id
    except Exception as exc:
        try:
            if conn_l1b.in_transaction:
                conn_l1b.rollback()
            clear_staging(conn_l2a)
            record_failed_run(
                conn_l2a,
                run_id=run_id,
                formula_registry_version=REGISTRY_VERSION,
                l1b_schema_fingerprint=schema_fp,
                selected_input_fingerprint=input_fp,
                selected_input_row_count=input_rows,
                started_at=started,
                error=exc,
            )
        finally:
            if own_l1b:
                conn_l1b.close()
            if own_l2a:
                conn_l2a.close()
        raise
    finally:
        if own_l1b:
            conn_l1b.close()
        if own_l2a:
            conn_l2a.close()


calculate_layer2a = run_layer2a
