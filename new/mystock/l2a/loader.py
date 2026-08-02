"""Read-only L1b snapshot loader used by the L2a runner and audits."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass


@dataclass(frozen=True)
class L1bSnapshot:
    """Rows selected during one SQLite read transaction."""

    report_keys: tuple[tuple[str, str, str], ...]
    facts: tuple[dict[str, object], ...]


def load_l1b_snapshot(conn: sqlite3.Connection) -> L1bSnapshot:
    """Materialize L1b rows without writing or consulting L1a/raw tables."""
    keys = conn.execute(
        """SELECT DISTINCT corp_code, bsns_year, reprt_code FROM (
        SELECT corp_code, bsns_year, reprt_code FROM l1b_dart_fs_bs
        UNION ALL SELECT corp_code, bsns_year, reprt_code FROM l1b_dart_fs_is
        UNION ALL SELECT corp_code, bsns_year, reprt_code FROM l1b_dart_fs_cf
        ) ORDER BY corp_code, bsns_year, reprt_code"""
    ).fetchall()
    facts: list[dict[str, object]] = []
    for table in (
        "l1b_dart_fs_bs",
        "l1b_dart_fs_is",
        "l1b_dart_fs_cf",
        "l1b_dart_financial_provenance",
    ):
        for row in conn.execute(f"SELECT * FROM {table} ORDER BY corp_code, bsns_year, reprt_code"):
            facts.append({"table": table, **{str(k): row[k] for k in row.keys()}})
    return L1bSnapshot(tuple((str(row[0]), str(row[1]), str(row[2])) for row in keys), tuple(facts))


load_inputs = load_l1b_snapshot
