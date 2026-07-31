"""Losslessly merge a diverged DART collection DB into the market-data DB."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from mystock.storage.database import connect, resolve_stored_path


class DartMergeError(Exception):
    """The merge preflight or transaction could not preserve all source data."""


@dataclass(frozen=True, slots=True)
class MergeResult:
    """Rows imported from the DART collection database."""

    ingestion_runs: int
    raw_files: int
    normalization_runs: int
    filings: int
    report_periods: int
    account_values: int


def _payload_sha256(path: Path, codec: str) -> str:
    payload = gzip.decompress(path.read_bytes()) if codec == "gzip" else path.read_bytes()
    return hashlib.sha256(payload).hexdigest()


def _unique_raw_rows(conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
    return conn.execute(
        "SELECT s.file_path, s.payload_sha256, s.storage_codec"
        " FROM source.l1a_raw_file s"
        " LEFT JOIN main.l1a_raw_file m"
        " ON m.source=s.source AND m.endpoint=s.endpoint"
        " AND m.request_fingerprint=s.request_fingerprint"
        " AND COALESCE(m.revision_token, '')=COALESCE(s.revision_token, '')"
        " WHERE s.source='dart' AND m.id IS NULL ORDER BY s.id"
    ).fetchall()


def _copy_raw_files(
    rows: list[tuple[str, str, str]], source_root: Path, destination_root: Path
) -> list[Path]:
    copied: list[Path] = []
    for stored_path, expected_sha, codec in rows:
        relative = Path(stored_path)
        if relative.is_absolute():
            raise DartMergeError(f"DART raw path must be relative: {relative}")
        source = resolve_stored_path(relative, source_root)
        destination = resolve_stored_path(relative, destination_root)
        if not source.is_file():
            raise DartMergeError(f"missing DART raw file: {source}")
        if _payload_sha256(source, codec) != expected_sha:
            raise DartMergeError(f"DART raw checksum mismatch: {source}")
        if destination.exists():
            if _payload_sha256(destination, codec) != expected_sha:
                raise DartMergeError(f"destination path contains different bytes: {destination}")
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        copied.append(destination)
    return copied


def _create_maps(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        BEGIN IMMEDIATE;
        CREATE TEMP TABLE ingestion_map (old_id INTEGER PRIMARY KEY, new_id INTEGER UNIQUE);
        INSERT INTO ingestion_map
        SELECT s.id,
               (SELECT COALESCE(MAX(id), 0) FROM main.l1a_ingestion_run)
               + ROW_NUMBER() OVER (ORDER BY s.id)
        FROM source.l1a_ingestion_run s
        WHERE s.source='dart' AND NOT EXISTS (
            SELECT 1 FROM main.l1a_ingestion_run m
            WHERE m.source=s.source AND m.kind=s.kind AND m.started_at=s.started_at
              AND COALESCE(m.finished_at, '')=COALESCE(s.finished_at, '')
              AND COALESCE(m.outcome, '')=COALESCE(s.outcome, '')
              AND COALESCE(m.detail_json, '')=COALESCE(s.detail_json, '')
        );

        CREATE TEMP TABLE raw_map (old_id INTEGER PRIMARY KEY, new_id INTEGER UNIQUE);
        INSERT INTO raw_map
        SELECT s.id,
               (SELECT COALESCE(MAX(id), 0) FROM main.l1a_raw_file)
               + ROW_NUMBER() OVER (ORDER BY s.id)
        FROM source.l1a_raw_file s
        WHERE s.source='dart' AND NOT EXISTS (
            SELECT 1 FROM main.l1a_raw_file m
            WHERE m.source=s.source AND m.endpoint=s.endpoint
              AND m.request_fingerprint=s.request_fingerprint
              AND COALESCE(m.revision_token, '')=COALESCE(s.revision_token, '')
        );

        CREATE TEMP TABLE filing_map (old_id INTEGER PRIMARY KEY, new_id INTEGER UNIQUE);
        INSERT INTO filing_map
        SELECT s.id,
               (SELECT COALESCE(MAX(id), 0) FROM main.l1b_filing)
               + ROW_NUMBER() OVER (ORDER BY s.id)
        FROM source.l1b_filing s
        WHERE NOT EXISTS (
            SELECT 1 FROM main.l1b_filing m WHERE m.receipt_no=s.receipt_no
        );

        CREATE TEMP TABLE period_map (old_id INTEGER PRIMARY KEY, new_id INTEGER UNIQUE);
        INSERT INTO period_map
        SELECT p.id,
               (SELECT COALESCE(MAX(id), 0) FROM main.l1b_report_period)
               + ROW_NUMBER() OVER (ORDER BY p.id)
        FROM source.l1b_report_period p JOIN filing_map f ON f.old_id=p.filing_id;
        """
    )


def _insert_rows(conn: sqlite3.Connection) -> MergeResult:
    counts = {
        "ingestion_runs": conn.execute("SELECT COUNT(*) FROM ingestion_map").fetchone()[0],
        "raw_files": conn.execute("SELECT COUNT(*) FROM raw_map").fetchone()[0],
        "filings": conn.execute("SELECT COUNT(*) FROM filing_map").fetchone()[0],
        "report_periods": conn.execute("SELECT COUNT(*) FROM period_map").fetchone()[0],
    }
    statements = """
        INSERT INTO main.l1a_ingestion_run
            (id, source, kind, started_at, finished_at, outcome, detail_json)
        SELECT x.new_id, s.source, s.kind, s.started_at, s.finished_at, s.outcome, s.detail_json
        FROM source.l1a_ingestion_run s JOIN ingestion_map x ON x.old_id=s.id;

        INSERT INTO main.l1a_raw_file
            (id, ingestion_run_id, source, endpoint, request_fingerprint, revision_token,
             request_json, requested_at, received_at, http_status, vendor_status,
             vendor_message, storage_codec, file_path, payload_sha256)
        SELECT r.new_id, i.new_id, s.source, s.endpoint, s.request_fingerprint,
               s.revision_token, s.request_json, s.requested_at, s.received_at,
               s.http_status, s.vendor_status, s.vendor_message, s.storage_codec,
               s.file_path, s.payload_sha256
        FROM source.l1a_raw_file s
        JOIN raw_map r ON r.old_id=s.id
        JOIN ingestion_map i ON i.old_id=s.ingestion_run_id;

        INSERT INTO main.l1a_normalization_run
            (raw_file_id, normalizer_version, outcome, detail_json, started_at, finished_at)
        SELECT r.new_id, n.normalizer_version, n.outcome, n.detail_json,
               n.started_at, n.finished_at
        FROM source.l1a_normalization_run n JOIN raw_map r ON r.old_id=n.raw_file_id;

        INSERT INTO main.l1b_filing
            (id, corporation_id, receipt_no, business_year, report_code, report_name,
             statement_scope, accepted_at, is_amendment, amends_receipt_no, created_at)
        SELECT f.new_id, mc.id, s.receipt_no, s.business_year, s.report_code, s.report_name,
               s.statement_scope, s.accepted_at, s.is_amendment, s.amends_receipt_no,
               s.created_at
        FROM source.l1b_filing s
        JOIN filing_map f ON f.old_id=s.id
        JOIN source.l1b_corporation sc ON sc.id=s.corporation_id
        JOIN main.l1b_corporation mc ON mc.corp_code=sc.corp_code;

        INSERT INTO main.l1b_report_period
            (id, filing_id, statement_kind, source_column, period_role, value_semantics,
             period_start, period_end, duration_days)
        SELECT p.new_id, f.new_id, s.statement_kind, s.source_column, s.period_role,
               s.value_semantics, s.period_start, s.period_end, s.duration_days
        FROM source.l1b_report_period s
        JOIN period_map p ON p.old_id=s.id JOIN filing_map f ON f.old_id=s.filing_id;

        INSERT INTO main.l1b_account_value
            (report_period_id, row_ordinal, statement_scope, source_account_id,
             account_name, account_detail, source_value_text, amount_text,
             currency, unit_multiplier)
        SELECT p.new_id, s.row_ordinal, s.statement_scope, s.source_account_id,
               s.account_name, s.account_detail, s.source_value_text, s.amount_text,
               s.currency, s.unit_multiplier
        FROM source.l1b_account_value s JOIN period_map p ON p.old_id=s.report_period_id;
        """
    for statement in statements.split(";"):
        if statement.strip():
            conn.execute(statement)
    normalization_runs = conn.execute(
        "SELECT COUNT(*) FROM source.l1a_normalization_run n"
        " JOIN raw_map r ON r.old_id=n.raw_file_id"
    ).fetchone()[0]
    account_values = conn.execute(
        "SELECT COUNT(*) FROM source.l1b_account_value a"
        " JOIN period_map p ON p.old_id=a.report_period_id"
    ).fetchone()[0]
    return MergeResult(
        **counts,
        normalization_runs=normalization_runs,
        account_values=account_values,
    )


def merge_dart_database(
    main_db: Path,
    source_db: Path,
    *,
    main_data_root: Path,
    temp_data_root: Path,
) -> MergeResult:
    """Import only source-only DART rows while preserving existing market rows."""
    conn = connect(main_db)
    copied: list[Path] = []
    try:
        conn.execute("ATTACH DATABASE ? AS source", (str(source_db),))
        raw_rows = _unique_raw_rows(conn)
        copied = _copy_raw_files(raw_rows, temp_data_root, main_data_root)
        _create_maps(conn)
        result = _insert_rows(conn)
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise DartMergeError(f"foreign key violations after merge: {violations[:5]}")
        conn.commit()
        return result
    except (DartMergeError, OSError, sqlite3.Error):
        conn.rollback()
        for path in copied:
            path.unlink(missing_ok=True)
        raise
    finally:
        conn.close()


def main() -> int:
    """Run the one-time DART database merge from explicit paths."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("main_db", type=Path)
    parser.add_argument("source_db", type=Path)
    parser.add_argument("--main-data-root", required=True, type=Path)
    parser.add_argument("--source-data-root", required=True, type=Path)
    args = parser.parse_args()
    result = merge_dart_database(
        args.main_db,
        args.source_db,
        main_data_root=args.main_data_root,
        temp_data_root=args.source_data_root,
    )
    print(
        f"merged: {result.ingestion_runs} runs, {result.raw_files} raws, "
        f"{result.normalization_runs} normalizations, {result.filings} filings, "
        f"{result.report_periods} periods, {result.account_values} account values"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
