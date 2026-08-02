"""Materialize one report-grain Layer 1b read snapshot."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True, slots=True)
class ReportSnapshot:
    corp_code: str
    period_end: str
    reprt_code: str
    dart_bsns_year: str
    period_months: int | None
    identity_status: str
    statements: Mapping[str, Mapping[str, object]]
    quarantine_reason: str | None


@dataclass(frozen=True, slots=True)
class L1bSnapshot:
    reports: tuple[ReportSnapshot, ...]


def _row_dict(row: sqlite3.Row) -> Mapping[str, object]:
    return MappingProxyType({str(key): row[key] for key in row.keys()})


def load_l1b_snapshot(conn: sqlite3.Connection) -> L1bSnapshot:
    """Read the complete current report universe inside the caller's snapshot."""
    statement_rows: dict[
        tuple[str, str, str],
        dict[str, Mapping[str, object]],
    ] = {}
    for table in ("fs_bs", "fs_is", "fs_cf"):
        for row in conn.execute(
            f"SELECT * FROM {table} ORDER BY corp_code,period_end,reprt_code"
        ):
            key = (str(row["corp_code"]), str(row["period_end"]), str(row["reprt_code"]))
            statement_rows.setdefault(key, {})[table] = _row_dict(row)

    quarantine: dict[tuple[str, str, str], str] = {}
    for row in conn.execute(
        """
        SELECT corp_code,dart_bsns_year,reprt_code,reason_code
        FROM financial_quarantine
        ORDER BY corp_code,dart_bsns_year,reprt_code,fetch_id DESC,reason_code
        """
    ):
        key = (
            str(row["corp_code"]),
            str(row["dart_bsns_year"]),
            str(row["reprt_code"]),
        )
        quarantine.setdefault(key, str(row["reason_code"]))

    reports: list[ReportSnapshot] = []
    for row in conn.execute(
        """
        SELECT corp_code,period_end,reprt_code,dart_bsns_year,
               period_months,identity_status
        FROM fiscal_period
        ORDER BY corp_code,period_end,reprt_code
        """
    ):
        report_key = (
            str(row["corp_code"]),
            str(row["period_end"]),
            str(row["reprt_code"]),
        )
        quarantine_key = (
            str(row["corp_code"]),
            str(row["dart_bsns_year"]),
            str(row["reprt_code"]),
        )
        reports.append(
            ReportSnapshot(
                corp_code=report_key[0],
                period_end=report_key[1],
                reprt_code=report_key[2],
                dart_bsns_year=quarantine_key[1],
                period_months=(
                    None if row["period_months"] is None else int(row["period_months"])
                ),
                identity_status=str(row["identity_status"]),
                statements=MappingProxyType(statement_rows.get(report_key, {})),
                quarantine_reason=quarantine.get(quarantine_key),
            )
        )
    return L1bSnapshot(tuple(reports))
