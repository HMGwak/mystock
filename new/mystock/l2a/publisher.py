"""Atomic append-only publication of staged L2a results."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime


def _now() -> str:
    return datetime.now(UTC).isoformat()


def publish_staged(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    formula_registry_version: str,
    l1b_schema_fingerprint: str,
    selected_input_fingerprint: str,
    selected_input_row_count: int,
    metadata: dict[str, object] | None = None,
) -> tuple[int, int]:
    """Publish every staged row in one transaction; return value/blocked counts."""
    values = conn.execute("SELECT * FROM temp.l2_stage_value").fetchall()
    blocked = conn.execute("SELECT * FROM temp.l2_stage_blocked").fetchall()
    started = _now()
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """INSERT INTO l2_compute_run
            (run_id, layer, status, formula_registry_version, l1b_schema_fingerprint,
             selected_input_fingerprint, selected_input_row_count, indicator_row_count,
             blocked_row_count, started_at, finished_at, error_code, error_message, metadata_json)
            VALUES (?, 'l2a', 'complete', ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?)""",
            (
                run_id,
                formula_registry_version,
                l1b_schema_fingerprint,
                selected_input_fingerprint,
                selected_input_row_count,
                len(values),
                len(blocked),
                started,
                _now(),
                json.dumps(metadata or {}, sort_keys=True),
            ),
        )
        conn.executemany(
            """INSERT INTO l2_indicator_value
            (run_id, corp_code, bsns_year, reprt_code, indicator_code, basis, value_text,
             status, reason_code, input_refs_json, input_fingerprint, provenance_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    run_id,
                    row["corp_code"],
                    row["bsns_year"],
                    row["reprt_code"],
                    row["indicator_code"],
                    row["basis"],
                    row["value_text"],
                    row["status"],
                    row["reason_code"],
                    row["input_refs_json"],
                    row["input_fingerprint"],
                    row["provenance_json"],
                )
                for row in values
            ],
        )
        conn.executemany(
            """INSERT INTO l2_blocked_report
            (run_id, corp_code, bsns_year, reprt_code, indicator_code, eligibility, reason_code,
             evidence_json, input_refs_json, input_fingerprint)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    run_id,
                    row["corp_code"],
                    row["bsns_year"],
                    row["reprt_code"],
                    row["indicator_code"],
                    row["eligibility"],
                    row["reason_code"],
                    row["evidence_json"],
                    row["input_refs_json"],
                    row["input_fingerprint"],
                )
                for row in blocked
            ],
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return len(values), len(blocked)


def record_failed_run(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    formula_registry_version: str,
    l1b_schema_fingerprint: str,
    selected_input_fingerprint: str,
    selected_input_row_count: int,
    started_at: str,
    error: BaseException,
    metadata: dict[str, object] | None = None,
) -> None:
    """Record a failed run separately, after all partial staging is discarded."""
    conn.execute(
        """INSERT INTO l2_compute_run
        (run_id, layer, status, formula_registry_version, l1b_schema_fingerprint,
         selected_input_fingerprint, selected_input_row_count, indicator_row_count,
         blocked_row_count, started_at, finished_at, error_code, error_message, metadata_json)
        VALUES (?, 'l2a', 'failed', ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?)""",
        (
            run_id,
            formula_registry_version,
            l1b_schema_fingerprint,
            selected_input_fingerprint,
            selected_input_row_count,
            started_at,
            _now(),
            type(error).__name__,
            str(error),
            json.dumps(metadata or {}, sort_keys=True),
        ),
    )
    conn.commit()
