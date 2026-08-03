"""Atomic current-snapshot reconciliation."""

from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass

from mystock.l2a.context import SnapshotValue


@dataclass(frozen=True, slots=True)
class ReconcileResult:
    inserted: int
    updated: int
    unchanged: int
    deleted: int
    status_counts: dict[str, int]


def reconcile_snapshot(
    conn: sqlite3.Connection,
    values: tuple[SnapshotValue, ...],
) -> ReconcileResult:
    """Reconcile the full current snapshot in one durable transaction."""
    existing = {
        (
            str(row["corp_code"]),
            str(row["period_end"]),
            str(row["reprt_code"]),
            str(row["indicator_code"]),
        ): (
            row["value_text"],
            str(row["status"]),
            row["reason_code"],
            str(row["unit"]),
            str(row["formula_inputs_json"]),
        )
        for row in conn.execute("SELECT * FROM indicator_value")
    }
    current = {value.key: value for value in values}
    inserted = sum(key not in existing for key in current)
    updated = sum(
        key in existing and existing[key] != value.payload
        for key, value in current.items()
    )
    unchanged = sum(
        key in existing and existing[key] == value.payload
        for key, value in current.items()
    )
    stale = set(existing) - set(current)

    conn.execute("BEGIN IMMEDIATE")
    try:
        for key, value in current.items():
            if key in existing and existing[key] == value.payload:
                continue
            conn.execute(
                """
                INSERT INTO indicator_value VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(corp_code,period_end,reprt_code,indicator_code)
                DO UPDATE SET value_text=excluded.value_text,
                              status=excluded.status,
                              reason_code=excluded.reason_code,
                              unit=excluded.unit,
                              formula_inputs_json=excluded.formula_inputs_json
                """,
                (*value.key, *value.payload),
            )
        conn.executemany(
            """
            DELETE FROM indicator_value
            WHERE corp_code=? AND period_end=? AND reprt_code=? AND indicator_code=?
            """,
            sorted(stale),
        )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return ReconcileResult(
        inserted=inserted,
        updated=updated,
        unchanged=unchanged,
        deleted=len(stale),
        status_counts=dict(sorted(Counter(value.status for value in values).items())),
    )
