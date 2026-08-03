"""Atomic current-snapshot reconciliation."""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from dataclasses import dataclass

from mystock.l2a.context import SnapshotValue

_TABLE_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


@dataclass(frozen=True, slots=True)
class ReconcileResult:
    inserted: int
    updated: int
    unchanged: int
    deleted: int
    status_counts: dict[str, int]


def _quote_ident(name: str) -> str:
    if _TABLE_NAME.fullmatch(name) is None:
        raise ValueError(f"invalid indicator table name: {name}")
    return '"' + name.replace('"', '""') + '"'


def _indicator_tables(conn: sqlite3.Connection) -> tuple[str, ...]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name"
    ).fetchall()
    return tuple(str(row[0]) for row in rows)


def _load_existing(
    conn: sqlite3.Connection,
) -> dict[tuple[str, str, str, str], tuple[str | None, str, str | None, str, str]]:
    existing: dict[
        tuple[str, str, str, str], tuple[str | None, str, str | None, str, str]
    ] = {}
    for table in _indicator_tables(conn):
        quoted = _quote_ident(table)
        for row in conn.execute(
            f"SELECT corp_code, period_end, reprt_code, value_text, status, "
            f"reason_code, unit, formula_inputs_json FROM {quoted}"
        ):
            key = (
                str(row[0]),
                str(row[1]),
                str(row[2]),
                table,
            )
            existing[key] = (
                row[3],
                str(row[4]),
                row[5],
                str(row[6]),
                str(row[7]),
            )
    return existing


def reconcile_snapshot(
    conn: sqlite3.Connection,
    values: tuple[SnapshotValue, ...],
) -> ReconcileResult:
    """Reconcile the full current snapshot in one durable transaction."""
    existing = _load_existing(conn)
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
    known_tables = set(_indicator_tables(conn))

    conn.execute("BEGIN IMMEDIATE")
    try:
        for key, value in current.items():
            table = value.table_name
            if table not in known_tables:
                raise ValueError(f"indicator table missing from schema: {table}")
            if key in existing and existing[key] == value.payload:
                continue
            quoted = _quote_ident(table)
            conn.execute(
                f"""
                INSERT INTO {quoted} VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(corp_code,period_end,reprt_code)
                DO UPDATE SET value_text=excluded.value_text,
                              status=excluded.status,
                              reason_code=excluded.reason_code,
                              unit=excluded.unit,
                              formula_inputs_json=excluded.formula_inputs_json
                """,
                (
                    value.corp_code,
                    value.period_end,
                    value.reprt_code,
                    *value.payload,
                ),
            )
        for corp_code, period_end, reprt_code, table_name in sorted(stale):
            quoted = _quote_ident(table_name)
            conn.execute(
                f"""
                DELETE FROM {quoted}
                WHERE corp_code=? AND period_end=? AND reprt_code=?
                """,
                (corp_code, period_end, reprt_code),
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
