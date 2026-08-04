"""Derive current L1b financial facts from proven, successful L1a payloads.

Freshness is intentionally defined by ``fnlttSinglAcntAll`` fetch history,
not by the newer of two filing-list receipts.  For each request key the most
recent successful payload is selected by ``fetched_at DESC, id DESC``.  Its
own rows must prove one complete receipt before any L1b fact is emitted.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from mystock.domain.period import period_months, period_start
from mystock.l1b import attached_layer1a, l1b_write_transaction
from mystock.manage.connection import assert_layer1b_a2_schema

_ROOT = Path(__file__).resolve().parents[1]
_MAP_PATH = _ROOT / "reference" / "account_map.json"
_DETECTOR_VERSION = "a2-financial-freshness-v1"
_NONSTANDARD_ACCOUNT_ID = "-표준계정코드 미사용-"
_BS_COLUMNS = (
    "total_assets",
    "total_liabilities",
    "total_equity",
    "current_assets",
    "current_liabilities",
    "non_current_assets",
    "non_current_liabilities",
    "inventories",
    "trade_receivables",
    "cash_and_equivalents",
    "short_term_financial_assets",
    "short_term_borrowings",
    "current_long_term_borrowings",
    "current_bonds",
    "long_term_borrowings",
    "bonds_payable",
)
_IS_COLUMNS = (
    "profit_before_tax",
    "net_income",
    "income_tax_expense",
    "operating_profit",
    "comprehensive_income",
    "revenue",
    "finance_income",
    "finance_costs",
    "interest_expense",
    "cost_of_sales",
    "gross_profit",
    "sga",
)
_CF_COLUMNS = ("cfo", "cfi", "cff", "cash_begin", "cash_end", "capex")
_STATEMENTS = {"BS", "IS", "CIS", "CF"}
_PAYLOAD_ROW_FIELDS = (
    "response_pos",
    "fs_div",
    "rcept_no",
    "reprt_code",
    "bsns_year",
    "corp_code",
    "sj_div",
    "sj_nm",
    "account_id",
    "account_nm",
    "account_detail",
    "thstrm_nm",
    "thstrm_amount",
    "thstrm_add_amount",
    "frmtrm_nm",
    "frmtrm_amount",
    "frmtrm_add_amount",
    "frmtrm_q_nm",
    "frmtrm_q_amount",
    "bfefrmtrm_nm",
    "bfefrmtrm_amount",
    "ord",
    "currency",
)


@dataclass(frozen=True)
class Payload:
    corp_code: str
    bsns_year: str
    reprt_code: str
    fs_div: str
    fetch_id: int
    fetched_at: str
    raw_file: str | None
    http_status: int | None
    api_status: str | None
    api_message: str | None
    row_count: int
    rows: tuple[sqlite3.Row, ...]
    payload_sha256: str | None


def _load_map(path: Path = _MAP_PATH) -> tuple[dict[str, Any], str, str]:
    raw = path.read_bytes()
    obj = json.loads(raw)
    version = str(obj.get("version", ""))
    columns = obj.get("columns")
    if not version or not isinstance(columns, dict):
        raise ValueError("account_map.json must contain version and columns")
    for name, spec in columns.items():
        if not isinstance(spec, dict) or not isinstance(spec.get("account_ids"), list):
            raise ValueError(f"invalid account map entry: {name}")
    return obj, version, hashlib.sha256(raw).hexdigest()


def _amount(value: str | None) -> int | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if not text or text in {"-", "—"}:
        return None
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    try:
        number = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"invalid numeric amount: {value!r}") from None
    if number != number.to_integral_value():
        raise ValueError(f"fractional amount is not valid for integer field: {value!r}")
    return int(number)


def _ord(row: sqlite3.Row) -> tuple[int, int]:
    try:
        return (0, int(row["ord"]))
    except (TypeError, ValueError):
        return (1, 0)


def _mapped(
    rows: list[sqlite3.Row], name: str, spec: dict[str, Any], mapping: dict[str, Any]
) -> tuple[Any, str | None, list[Any]]:
    ids = [
        str(value) for value in spec["account_ids"] if value and value != _NONSTANDARD_ACCOUNT_ID
    ]
    aliases = mapping.get("id_prefix_aliases", {})
    if aliases:
        legacy = set()
        for aid in ids:
            for new_prefix, old_prefix in aliases.items():
                if aid.startswith(new_prefix):
                    legacy.add(old_prefix + aid[len(new_prefix):])
        ids = ids + sorted(legacy)
    candidates = [row for row in rows if row["account_id"] in ids]
    fallback = False
    if not candidates:
        accepted_names = [spec.get("name_ko")] + list(spec.get("name_variants", []))
        accepted_names = [n for n in accepted_names if n]
        if accepted_names:
            candidates = [
                row
                for row in rows
                if row["account_id"] == _NONSTANDARD_ACCOUNT_ID
                and row["account_nm"] in accepted_names
            ]
            fallback = bool(candidates)
    if not candidates:
        return None, None, []
    candidates.sort(
        key=lambda row: (
            ids.index(row["account_id"]) if not fallback else 0,
            0 if row["sj_div"] == "IS" else 1,
            _ord(row),
            row["response_pos"],
        )
    )
    first = candidates[0]
    same_priority = (
        candidates
        if fallback
        else [row for row in candidates if row["account_id"] == first["account_id"]]
    )
    values: list[Any] = []
    for row in same_priority:
        try:
            parsed = _amount(row["thstrm_amount"])
        except ValueError as exc:
            raise ValueError(
                "invalid thstrm_amount for "
                f"account_id={row['account_id']!r}, corp_code={row['corp_code']!r}, "
                f"bsns_year={row['bsns_year']!r}, reprt_code={row['reprt_code']!r}"
            ) from exc
        if parsed not in values:
            values.append(parsed)
    if len(values) > 1:
        return None, first["sj_div"], values
    return values[0], first["sj_div"], []


def _fingerprint(rows: tuple[sqlite3.Row, ...]) -> str:
    """Hash canonical financial-row content, excluding fetch-local metadata."""
    normalized = [
        {field: row[field] for field in _PAYLOAD_ROW_FIELDS}
        for row in sorted(rows, key=lambda row: int(row["response_pos"]))
    ]
    canonical = json.dumps(
        normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    return hashlib.sha256(canonical).hexdigest()


def _successful_payloads(conn: sqlite3.Connection) -> list[Payload]:
    """Return every successful payload, ordered for deterministic selection.

    ``api_status='000'`` is the DART success contract.  Live collection
    records HTTP 200; fixtures and historical reloads predate that field, so
    NULL remains accepted rather than inventing a failed HTTP result.
    """
    fetches = conn.execute(
        """
        SELECT id, params_json, fetched_at, raw_file, http_status, api_status,
               api_message, row_count
        FROM l1a.fetch
        WHERE source = 'dart' AND endpoint = 'fnlttSinglAcntAll.json'
          AND api_status = '000' AND (http_status IS NULL OR http_status = 200)
        ORDER BY fetched_at DESC, id DESC
        """
    ).fetchall()
    payloads: list[Payload] = []
    for fetch in fetches:
        try:
            params = json.loads(fetch["params_json"])
            key = (
                str(params["corp_code"]),
                str(params["bsns_year"]),
                str(params["reprt_code"]),
                str(params["fs_div"]),
            )
        except (TypeError, KeyError, json.JSONDecodeError):
            continue
        if key[3] not in {"CFS", "OFS"}:
            continue
        rows = tuple(
            conn.execute(
                "SELECT r.*, a.account_id, a.account_nm, a.account_detail "
                "FROM l1a.dart_financial_row r "
                "JOIN l1a.dart_account a ON a.account_pk = r.account_pk "
                "WHERE r.fetch_id = ? ORDER BY r.response_pos",
                (fetch["id"],),
            ).fetchall()
        )
        payloads.append(
            Payload(
                *key,
                fetch_id=int(fetch["id"]),
                fetched_at=str(fetch["fetched_at"]),
                raw_file=fetch["raw_file"],
                http_status=fetch["http_status"],
                api_status=fetch["api_status"],
                api_message=fetch["api_message"],
                row_count=int(fetch["row_count"]),
                rows=rows,
                payload_sha256=_fingerprint(rows),
            )
        )
    return sorted(
        payloads,
        key=lambda item: (
            item.corp_code,
            item.bsns_year,
            item.reprt_code,
            item.fs_div,
            item.fetched_at,
            item.fetch_id,
        ),
    )


def _latest_payloads(successful: list[Payload]) -> list[Payload]:
    """Select one latest successful payload per request key."""
    selected: dict[tuple[str, str, str, str], Payload] = {}
    for payload in sorted(
        successful, key=lambda item: (item.fetched_at, item.fetch_id), reverse=True
    ):
        selected.setdefault(
            (payload.corp_code, payload.bsns_year, payload.reprt_code, payload.fs_div), payload
        )
    return [selected[key] for key in sorted(selected)]


def _single_receipt(payload: Payload) -> str | None:
    receipts = {str(row["rcept_no"]).strip() for row in payload.rows if row["rcept_no"]}
    missing_receipt = any(
        not row["rcept_no"] or not str(row["rcept_no"]).strip() for row in payload.rows
    )
    if len(receipts) != 1 or missing_receipt:
        return None
    return next(iter(receipts))


def _same_receipt_conflicts(
    successful: list[Payload],
) -> dict[tuple[str, str, str, str], list[Payload]]:
    """Return request keys with divergent content for one payload receipt."""
    grouped: dict[tuple[str, str, str, str, str], list[Payload]] = {}
    for payload in successful:
        receipt = _single_receipt(payload)
        if receipt is not None:
            grouped.setdefault(
                (payload.corp_code, payload.bsns_year, payload.reprt_code, payload.fs_div, receipt),
                [],
            ).append(payload)
    conflicts: dict[tuple[str, str, str, str], list[Payload]] = {}
    for group_key, payloads in grouped.items():
        if len({payload.payload_sha256 for payload in payloads}) > 1:
            conflicts.setdefault(group_key[:4], []).extend(payloads)
    return conflicts


def _failed_only_payloads(
    conn: sqlite3.Connection, successful: set[tuple[str, str, str, str]]
) -> list[Payload]:
    """Return the newest attempt for keys that have never succeeded."""
    rows = conn.execute(
        """
        SELECT id, params_json, fetched_at, raw_file, http_status, api_status,
               api_message, row_count
        FROM l1a.fetch
        WHERE source = 'dart' AND endpoint = 'fnlttSinglAcntAll.json'
        ORDER BY fetched_at DESC, id DESC
        """
    ).fetchall()
    selected: dict[tuple[str, str, str, str], sqlite3.Row] = {}
    for row in rows:
        try:
            params = json.loads(row["params_json"])
            key = (
                str(params["corp_code"]),
                str(params["bsns_year"]),
                str(params["reprt_code"]),
                str(params["fs_div"]),
            )
        except (TypeError, KeyError, json.JSONDecodeError):
            continue
        if key[3] in {"CFS", "OFS"}:
            selected.setdefault(key, row)
    return [
        Payload(
            *key,
            fetch_id=int(row["id"]),
            fetched_at=str(row["fetched_at"]),
            raw_file=row["raw_file"],
            http_status=row["http_status"],
            api_status=row["api_status"],
            api_message=row["api_message"],
            row_count=int(row["row_count"]),
            rows=(),
            payload_sha256=None,
        )
        for key, row in sorted(selected.items())
        if key not in successful
    ]


def _payload_problem(payload: Payload) -> tuple[str, dict[str, Any]] | None:
    """Validate the selected payload itself; do not fall back when it fails."""
    evidence: dict[str, Any] = {
        "fetch_id": payload.fetch_id,
        "fetched_at": payload.fetched_at,
        "raw_file": payload.raw_file,
        "api_status": payload.api_status,
        "http_status": payload.http_status,
        "row_count": payload.row_count,
        "observed_rows": len(payload.rows),
    }
    if not payload.raw_file or not str(payload.raw_file).strip():
        return "RAW_PROVENANCE_MISSING", evidence
    if not payload.rows:
        return "EMPTY_SUCCESS_PAYLOAD", evidence
    if payload.row_count != len(payload.rows):
        return "INCOMPLETE_PAYLOAD", evidence
    receipts = sorted({str(row["rcept_no"]).strip() for row in payload.rows if row["rcept_no"]})
    evidence["receipts"] = receipts
    missing_receipt = any(
        not row["rcept_no"] or not str(row["rcept_no"]).strip() for row in payload.rows
    )
    if not receipts or missing_receipt:
        return "INCOMPLETE_PAYLOAD", evidence
    if len(receipts) != 1:
        statement_receipts = {
            statement: sorted(
                {
                    str(row["rcept_no"]).strip()
                    for row in payload.rows
                    if row["sj_div"] == statement and row["rcept_no"]
                }
            )
            for statement in _STATEMENTS
            if any(row["sj_div"] == statement for row in payload.rows)
        }
        evidence["statement_receipts"] = statement_receipts
        present_receipts = {values[0] for values in statement_receipts.values() if len(values) == 1}
        if len(present_receipts) > 1 and all(
            len(values) == 1 for values in statement_receipts.values()
        ):
            return "CROSS_STATEMENT_RECEIPT_MISMATCH", evidence
        return "MIXED_PAYLOAD_RECEIPTS", evidence
    for row in payload.rows:
        if (
            row["corp_code"] != payload.corp_code
            or row["bsns_year"] != payload.bsns_year
            or row["reprt_code"] != payload.reprt_code
            or row["fs_div"] != payload.fs_div
        ):
            return "INCOMPLETE_PAYLOAD", evidence
    if not any(row["sj_div"] in _STATEMENTS for row in payload.rows):
        return "INCOMPLETE_PAYLOAD", evidence
    return None


def _record_quarantine(
    conn: sqlite3.Connection,
    payload: Payload,
    reason: str,
    evidence: dict[str, Any],
    period_end_value: str | None = None,
) -> None:
    conn.execute(
        """INSERT INTO financial_quarantine
           (corp_code, dart_bsns_year, reprt_code, fs_div, fetch_id, reason_code,
            period_end, evidence_json, detector_version)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            payload.corp_code,
            payload.bsns_year,
            payload.reprt_code,
            payload.fs_div,
            payload.fetch_id,
            reason,
            period_end_value,
            json.dumps(evidence, ensure_ascii=False, sort_keys=True),
            _DETECTOR_VERSION,
        ),
    )


def _record_provenance(
    conn: sqlite3.Connection, payload: Payload, receipt: str, period: sqlite3.Row
) -> None:
    if payload.payload_sha256 is None:
        raise RuntimeError("selected successful payload has no fingerprint")
    conn.execute(
        """INSERT INTO financial_provenance
           (corp_code, period_end, reprt_code, fs_div, dart_bsns_year,
            fetch_id, fetched_at, raw_file, payload_rcept_no, payload_sha256,
            http_status, api_status, api_message)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            payload.corp_code,
            period["period_end"],
            payload.reprt_code,
            payload.fs_div,
            payload.bsns_year,
            payload.fetch_id,
            payload.fetched_at,
            payload.raw_file,
            receipt,
            payload.payload_sha256,
            payload.http_status,
            payload.api_status,
            payload.api_message,
        ),
    )


def _derive_one(
    conn: sqlite3.Connection,
    rows: list[sqlite3.Row],
    mapping: dict[str, Any],
    table: str,
    columns: tuple[str, ...],
    statement: str,
    period: sqlite3.Row,
) -> int:
    if not rows:
        return 0
    first = rows[0]
    end = date.fromisoformat(str(period["period_end"]))
    if statement == "BS":
        months = None
    elif statement == "IS" and first["reprt_code"] != "11011":
        months = period_months(statement, first["reprt_code"])
    else:
        months = int(period["period_months"])
    start = period_start(end, months)
    receipts = {str(row["rcept_no"]) for row in rows}
    if len(receipts) != 1:
        raise RuntimeError("selected payload violated receipt validation")
    values: dict[str, Any] = {}
    mapping_conflicts: dict[str, Any] = {}
    chosen_div = statement
    for name in columns:
        spec = mapping["columns"].get(name)
        if not spec:
            raise ValueError(f"account map is missing required column: {name}")
        value, sj_div, conflict = _mapped(rows, name, spec, mapping)
        if conflict:
            mapping_conflicts[name] = conflict
        values[name] = value
        if statement == "IS" and sj_div:
            chosen_div = sj_div
    if statement == "IS":
        parent_id = (
            "ifrs-full_ProfitLossAttributableToOwnersOfParent"
            if first["fs_div"] == "CFS"
            else "ifrs-full_ProfitLoss"
        )
        parent, _sj_div, conflict = _mapped(
            rows, "net_income_parent", {"account_ids": [parent_id]}, mapping
        )
        if conflict:
            raise ValueError(
                f"conflicting values for net_income_parent at receipt={first['rcept_no']!r}"
            )
        values["net_income_parent"] = parent
    currencies = [
        str(row["currency"]).strip()
        for row in rows
        if row["currency"] and str(row["currency"]).strip()
    ]
    if len(set(currencies)) > 1:
        raise ValueError(
            f"conflicting currencies at receipt={first['rcept_no']!r}: {sorted(set(currencies))!r}"
        )
    names = ["corp_code", "period_end", "reprt_code", "dart_bsns_year", "fs_div"]
    row_values: list[Any] = [
        first["corp_code"],
        end.isoformat(),
        first["reprt_code"],
        first["bsns_year"],
        first["fs_div"],
    ]
    if statement == "IS":
        names.append("sj_div")
        row_values.append(chosen_div)
    if statement != "BS":
        names.extend(["period_start", "period_months"])
        row_values.extend([start.isoformat() if start else None, months])
    names.extend(["currency", *columns])
    row_values.append(currencies[0] if currencies else None)
    row_values.extend(values[name] for name in columns)
    if statement == "IS":
        names.append("net_income_parent")
        row_values.append(values["net_income_parent"])
    names.extend(["source_rcept_no", "mapping_conflicts_json"])
    row_values.extend(
        [
            first["rcept_no"],
            json.dumps(mapping_conflicts, ensure_ascii=False, sort_keys=True)
            if mapping_conflicts
            else None,
        ]
    )
    conn.execute(
        f"INSERT INTO {table} ({','.join(names)}) VALUES ({','.join('?' for _ in names)})",
        row_values,
    )
    return 1


def derive_accounts(
    l1b_conn: sqlite3.Connection,
    layer1a_db_path: Path | str,
    account_map_path: Path | str | None = None,
    *,
    commit: bool = True,
) -> int:
    """Rebuild financial facts from latest valid payloads and quarantine blocks."""
    mapping, version, digest = _load_map(Path(account_map_path) if account_map_path else _MAP_PATH)
    assert_layer1b_a2_schema(l1b_conn)
    with (
        attached_layer1a(l1b_conn, layer1a_db_path),
        l1b_write_transaction(l1b_conn, commit=commit),
    ):
        for table in (
            "fs_bs",
            "fs_is",
            "fs_cf",
            "financial_provenance",
            "financial_quarantine",
        ):
            l1b_conn.execute(f"DELETE FROM {table}")
        l1b_conn.execute(
            "INSERT OR REPLACE INTO meta(key,value) VALUES ('account_map_version',?)",
            (version,),
        )
        l1b_conn.execute(
            "INSERT OR REPLACE INTO meta(key,value) VALUES ('account_map_sha256',?)",
            (digest,),
        )
        periods: dict[tuple[str, str, str], list[sqlite3.Row]] = {}
        for row in l1b_conn.execute(
            """SELECT corp_code, period_end, reprt_code, dart_bsns_year,
                      period_months, identity_status
               FROM fiscal_period"""
        ):
            periods.setdefault(
                (str(row["corp_code"]), str(row["dart_bsns_year"]), str(row["reprt_code"])),
                [],
            ).append(row)
        valid: dict[tuple[str, str, str, str], Payload] = {}
        successful = _successful_payloads(l1b_conn)
        payloads = _latest_payloads(successful)
        conflicts = _same_receipt_conflicts(successful)
        for _key, conflict_payloads in conflicts.items():
            evidence = {
                "payloads": [
                    {
                        "fetch_id": item.fetch_id,
                        "raw_file": item.raw_file,
                        "payload_rcept_no": _single_receipt(item),
                        "payload_sha256": item.payload_sha256,
                    }
                    for item in sorted(conflict_payloads, key=lambda item: item.fetch_id)
                ]
            }
            for payload in conflict_payloads:
                _record_quarantine(l1b_conn, payload, "SAME_RECEIPT_PAYLOAD_CONFLICT", evidence)
        for payload in payloads:
            key = (payload.corp_code, payload.bsns_year, payload.reprt_code, payload.fs_div)
            if key in conflicts:
                continue
            problem = _payload_problem(payload)
            if problem is not None:
                _record_quarantine(l1b_conn, payload, *problem)
                continue
            valid[(payload.corp_code, payload.bsns_year, payload.reprt_code, payload.fs_div)] = (
                payload
            )
        successful_keys = {
            (payload.corp_code, payload.bsns_year, payload.reprt_code, payload.fs_div)
            for payload in payloads
        }
        for payload in _failed_only_payloads(l1b_conn, successful_keys):
            alternate_key = (
                payload.corp_code,
                payload.bsns_year,
                payload.reprt_code,
                "OFS" if payload.fs_div == "CFS" else "CFS",
            )
            if alternate_key in successful_keys:
                continue
            _record_quarantine(
                l1b_conn,
                payload,
                "NO_SUCCESSFUL_PAYLOAD",
                {
                    "fetch_id": payload.fetch_id,
                    "fetched_at": payload.fetched_at,
                    "http_status": payload.http_status,
                    "api_status": payload.api_status,
                    "raw_file": payload.raw_file,
                },
            )

        written = 0
        report_keys = sorted(
            {(payload.corp_code, payload.bsns_year, payload.reprt_code) for payload in payloads}
        )
        for corp_code, bsns_year, reprt_code in report_keys:
            # CFS/OFS is chosen at report grain. A valid CFS payload wins;
            # OFS is used only when no successful valid CFS payload exists.
            cfs_key = (corp_code, bsns_year, reprt_code, "CFS")
            if any(
                item.corp_code == corp_code
                and item.bsns_year == bsns_year
                and item.reprt_code == reprt_code
                and item.fs_div == "CFS"
                for item in payloads
            ):
                payload = valid.get(cfs_key)
            else:
                payload = valid.get((corp_code, bsns_year, reprt_code, "OFS"))
            if payload is None:
                continue
            period_candidates = periods.get((corp_code, bsns_year, reprt_code), [])
            if len(period_candidates) != 1:
                _record_quarantine(
                    l1b_conn,
                    payload,
                    (
                        "FISCAL_PERIOD_NOT_FOUND"
                        if not period_candidates
                        else "FISCAL_PERIOD_AMBIGUOUS"
                    ),
                    {"matching_period_ends": [row["period_end"] for row in period_candidates]},
                )
                continue
            period = period_candidates[0]
            if period["identity_status"] != "resolved" or period["period_months"] is None:
                _record_quarantine(
                    l1b_conn,
                    payload,
                    "FISCAL_PERIOD_UNRESOLVED",
                    {"identity_status": period["identity_status"]},
                    str(period["period_end"]),
                )
                continue
            rows = [row for row in payload.rows if row["sj_div"] in _STATEMENTS]
            receipts = {str(row["rcept_no"]) for row in rows}
            if len(receipts) != 1:
                # Defensive: the payload validator already rejects this, but
                # keep report-level statement receipt proof explicit.
                _record_quarantine(
                    l1b_conn,
                    payload,
                    "CROSS_STATEMENT_RECEIPT_MISMATCH",
                    {"fetch_id": payload.fetch_id, "receipts": sorted(receipts)},
                )
                continue
            _record_provenance(l1b_conn, payload, next(iter(receipts)), period)
            by_statement = {statement: [] for statement in _STATEMENTS}
            for row in rows:
                by_statement[str(row["sj_div"])].append(row)
            if by_statement["BS"]:
                written += _derive_one(
                    l1b_conn,
                    by_statement["BS"],
                    mapping,
                    "fs_bs",
                    _BS_COLUMNS,
                    "BS",
                    period,
                )
            if by_statement["IS"] or by_statement["CIS"]:
                written += _derive_one(
                    l1b_conn,
                    by_statement["IS"] + by_statement["CIS"],
                    mapping,
                    "fs_is",
                    _IS_COLUMNS,
                    "IS",
                    period,
                )
            if by_statement["CF"]:
                written += _derive_one(
                    l1b_conn,
                    by_statement["CF"],
                    mapping,
                    "fs_cf",
                    _CF_COLUMNS,
                    "CF",
                    period,
                )
        return written
