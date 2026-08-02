"""TEMP staging tables used to validate a complete run before publication."""

from __future__ import annotations

import sqlite3


def create_staging(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        DROP TABLE IF EXISTS temp.l2_stage_value;
        DROP TABLE IF EXISTS temp.l2_stage_blocked;
        CREATE TEMP TABLE l2_stage_value (
            corp_code TEXT NOT NULL, bsns_year TEXT NOT NULL, reprt_code TEXT NOT NULL,
            indicator_code TEXT NOT NULL, basis TEXT NOT NULL, value_text TEXT,
            status TEXT NOT NULL, reason_code TEXT, input_refs_json TEXT NOT NULL,
            input_fingerprint TEXT NOT NULL, provenance_json TEXT NOT NULL,
            PRIMARY KEY (corp_code, bsns_year, reprt_code, indicator_code, basis)
        );
        CREATE TEMP TABLE l2_stage_blocked (
            corp_code TEXT NOT NULL, bsns_year TEXT NOT NULL, reprt_code TEXT NOT NULL,
            indicator_code TEXT NOT NULL, eligibility TEXT NOT NULL, reason_code TEXT NOT NULL,
            evidence_json TEXT NOT NULL, input_refs_json TEXT NOT NULL,
            input_fingerprint TEXT NOT NULL,
            PRIMARY KEY (corp_code, bsns_year, reprt_code, indicator_code)
        );
        """
    )


def clear_staging(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS temp.l2_stage_value")
    conn.execute("DROP TABLE IF EXISTS temp.l2_stage_blocked")
