"""Derive wide L1b financial statements from L1a account rows.

Only ``account_id`` participates in mapping.  The first ID in
``account_map.json`` wins; equal-priority rows with different values are
recorded in ``mapping_conflicts_json`` instead of being silently overwritten.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from mystock.db.derive import attached_layer1a
from mystock.db.derive.period import period_end, period_months, period_start

_ROOT = Path(__file__).resolve().parents[2]
_MAP_PATH = _ROOT / "reference" / "account_map.json"

_BS_COLUMNS = (
    "total_assets", "total_liabilities", "total_equity", "current_assets",
    "current_liabilities", "non_current_assets", "non_current_liabilities",
    "inventories", "trade_receivables",
)
_IS_COLUMNS = (
    "profit_before_tax", "net_income", "income_tax_expense", "operating_profit",
    "comprehensive_income", "revenue", "finance_income", "finance_costs",
    "eps_basic", "eps_diluted", "cost_of_sales", "gross_profit", "sga",
)
_CF_COLUMNS = ("cfo", "cfi", "cff", "cash_begin", "cash_end", "capex")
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


def _amount(value: str | None, *, decimal: bool = False) -> int | float | None:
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
    if decimal:
        return float(number)
    if number != number.to_integral_value():
        raise ValueError(f"fractional amount is not valid for integer field: {value!r}")
    return int(number)


def _iso_date(value: str | None) -> str | None:
    if value and len(value) == 8 and value.isdigit():
        return f"{value[:4]}-{value[4:6]}-{value[6:8]}"
    return value or None


def _ord(row: sqlite3.Row) -> tuple[int, int]:
    try:
        return (0, int(row["ord"]))
    except (TypeError, ValueError):
        return (1, 0)


def _mapped(
    rows: list[sqlite3.Row], name: str, spec: dict[str, Any]
) -> tuple[Any, str | None, list[Any]]:
    ids = [
        str(value)
        for value in spec["account_ids"]
        if value and value != "-표준계정코드 미사용-"
    ]
    candidates = [row for row in rows if row["account_id"] in ids]
    if not candidates:
        return None, None, []
    # account-ID priority is authoritative; IS is preferred over CIS only as a
    # deterministic tie-break when both divisions expose the same ID.
    candidates.sort(
        key=lambda row: (
            ids.index(row["account_id"]),
            0 if row["sj_div"] == "IS" else 1,
            _ord(row),
            row["response_pos"],
        )
    )
    first = candidates[0]
    decimal = name in {"eps_basic", "eps_diluted"}
    try:
        value = _amount(first["thstrm_amount"], decimal=decimal)
    except ValueError as exc:
        raise ValueError(
            "invalid thstrm_amount for "
            f"account_id={first['account_id']!r}, corp_code={first['corp_code']!r}, "
            f"bsns_year={first['bsns_year']!r}, reprt_code={first['reprt_code']!r}"
        ) from exc
    same_priority = [r for r in candidates if r["account_id"] == first["account_id"]]
    values = []
    for row in same_priority:
        try:
            parsed = _amount(row["thstrm_amount"], decimal=decimal)
        except ValueError as exc:
            raise ValueError(
                "invalid thstrm_amount for "
                f"account_id={row['account_id']!r}, corp_code={row['corp_code']!r}, "
                f"bsns_year={row['bsns_year']!r}, reprt_code={row['reprt_code']!r}"
            ) from exc
        if parsed not in values:
            values.append(parsed)
    conflict = values if len(values) > 1 else []
    return value, first["sj_div"], conflict


def _available_metadata(conn: sqlite3.Connection) -> dict[str, tuple[str | None, int]]:
    rows = conn.execute(
        "SELECT rcept_no, corp_code, bsns_year, reprt_code, rcept_date, "
        "is_correction FROM l1b_dart_filing"
    ).fetchall()
    grouped: dict[tuple[str, str, str], list[sqlite3.Row]] = {}
    for row in rows:
        grouped.setdefault((row["corp_code"], row["bsns_year"], row["reprt_code"]), []).append(row)
    out: dict[str, tuple[str | None, int]] = {}
    for group in grouped.values():
        corrections = [r for r in group if r["is_correction"]]
        for row in group:
            available = row["rcept_date"]
            later = any(
                (c["rcept_date"], c["rcept_no"]) > (available, row["rcept_no"])
                for c in corrections
                if c["rcept_date"] is not None and available is not None
            )
            out[row["rcept_no"]] = (available, int(later))
    return out


def _derive_one(
    conn: sqlite3.Connection,
    rows: list[sqlite3.Row],
    mapping: dict[str, Any],
    filing_meta: dict[str, tuple[str | None, int]],
    table: str,
    columns: tuple[str, ...],
    statement: str,
) -> int:
    if not rows:
        return 0
    first = rows[0]
    fiscal_month = first["fiscal_month"]
    if fiscal_month is None:
        corp = conn.execute(
            "SELECT fiscal_month FROM l1b_dart_corp WHERE corp_code = ?",
            (first["corp_code"],),
        ).fetchone()
        fiscal_month = corp["fiscal_month"] if corp else None
    if fiscal_month is None:
        raise ValueError(
            "missing fiscal month for financial facts: "
            f"corp_code={first['corp_code']!r}, bsns_year={first['bsns_year']!r}, "
            f"reprt_code={first['reprt_code']!r}, fs_div={first['fs_div']!r}"
        )
    end = period_end(first["bsns_year"], first["reprt_code"], int(fiscal_month))
    months = period_months(statement, first["reprt_code"])
    start = period_start(end, months)
    missing_receipt = [r["response_pos"] for r in rows if not r["rcept_no"]]
    if missing_receipt:
        raise ValueError(
            "financial row missing source receipt: "
            f"corp_code={first['corp_code']!r}, bsns_year={first['bsns_year']!r}, "
            f"reprt_code={first['reprt_code']!r}, fs_div={first['fs_div']!r}, "
            f"response_pos={missing_receipt!r}"
        )
    receipts = {r["rcept_no"] for r in rows}
    if len(receipts) != 1:
        raise ValueError(
            "conflicting source receipts for financial facts: "
            f"corp_code={first['corp_code']!r}, bsns_year={first['bsns_year']!r}, "
            f"reprt_code={first['reprt_code']!r}, fs_div={first['fs_div']!r}, "
            f"receipts={sorted(receipts)!r}"
        )
    source = rows[0]["rcept_no"]
    available, later = filing_meta.get(source, (None, 0))
    values: dict[str, Any] = {}
    conflicts: dict[str, Any] = {}
    chosen_div = statement
    for name in columns:
        spec = mapping["columns"].get(name)
        if not spec:
            raise ValueError(f"account map is missing required column: {name}")
        value, sj_div, conflict = _mapped(rows, name, spec)
        values[name] = value
        if statement == "IS" and sj_div:
            chosen_div = sj_div
        if conflict:
            raise ValueError(
                f"conflicting values for {name} at "
                f"corp_code={first['corp_code']!r}, bsns_year={first['bsns_year']!r}, "
                f"reprt_code={first['reprt_code']!r}, fs_div={first['fs_div']!r}: {conflict!r}"
            )
    currencies = [r["currency"].strip() for r in rows if r["currency"] and r["currency"].strip()]
    currency = currencies[0] if currencies else None
    if len(set(currencies)) > 1:
        raise ValueError(
            f"conflicting currencies at corp_code={first['corp_code']!r}, "
            f"bsns_year={first['bsns_year']!r}, reprt_code={first['reprt_code']!r}: "
            f"{sorted(set(currencies))!r}"
        )
    row_values: list[Any] = [
        first["corp_code"], first["bsns_year"], first["reprt_code"], first["fs_div"]
    ]
    if statement == "IS":
        row_values.append(chosen_div)
    row_values.extend([end.isoformat(), start.isoformat() if start else None, months, currency])
    row_values.extend(values.get(name) for name in columns)
    row_values.extend(
        [
            source,
            available,
            later,
            json.dumps(conflicts, ensure_ascii=False, sort_keys=True)
            if conflicts
            else None,
        ]
    )
    placeholders = ",".join("?" for _ in row_values)
    names = ["corp_code", "bsns_year", "reprt_code", "fs_div"]
    if statement == "IS":
        names.append("sj_div")
    names.extend(
        [
            "period_end", "period_start", "period_months", "currency", *columns,
            "source_rcept_no", "available_at", "has_later_correction",
            "mapping_conflicts_json",
        ]
    )
    conn.execute(
        f"INSERT OR REPLACE INTO {table} ({','.join(names)}) VALUES ({placeholders})",
        row_values,
    )
    return 1


def derive_accounts(
    l1b_conn: sqlite3.Connection,
    layer1a_db_path: Path | str,
    account_map_path: Path | str | None = None,
) -> int:
    """Build wide BS/IS/CF facts and record account-map version/hash."""
    mapping, version, digest = _load_map(Path(account_map_path) if account_map_path else _MAP_PATH)
    with attached_layer1a(l1b_conn, layer1a_db_path), l1b_conn:
        l1b_conn.execute("DELETE FROM l1b_dart_fs_bs")
        l1b_conn.execute("DELETE FROM l1b_dart_fs_is")
        l1b_conn.execute("DELETE FROM l1b_dart_fs_cf")
        l1b_conn.execute(
            "INSERT OR REPLACE INTO meta_l1b(key,value) VALUES ('account_map_version',?)",
            (version,),
        )
        l1b_conn.execute(
            "INSERT OR REPLACE INTO meta_l1b(key,value) VALUES ('account_map_sha256',?)",
            (digest,),
        )
        filing_meta = _available_metadata(l1b_conn)
        unsupported = l1b_conn.execute(
            "SELECT DISTINCT fs_div FROM l1a.dart_financial_row "
            "WHERE fs_div NOT IN ('CFS', 'OFS')"
        ).fetchall()
        if unsupported:
            raise ValueError(
                "unsupported financial fs_div values: "
                f"{[r[0] for r in unsupported]!r}"
            )
        query = """
            SELECT r.*, c.fiscal_month
            FROM l1a.dart_financial_row r
            LEFT JOIN (
                SELECT c.corp_code, CAST(c.acc_mt AS INTEGER) AS fiscal_month
                FROM l1a.dart_company c
                WHERE c.fetch_id = (
                    SELECT MAX(c2.fetch_id) FROM l1a.dart_company c2
                    WHERE c2.corp_code = c.corp_code
                )
            ) c ON c.corp_code = r.corp_code
            WHERE r.sj_div IN ('BS','IS','CIS','CF')
              AND r.account_id IS NOT NULL
              AND r.account_id <> '-표준계정코드 미사용-'
              AND (
                    r.fs_div = 'CFS'
                    OR NOT EXISTS (
                        SELECT 1 FROM l1a.dart_financial_row cfs
                        WHERE cfs.corp_code = r.corp_code AND cfs.bsns_year = r.bsns_year
                          AND cfs.reprt_code = r.reprt_code AND cfs.fs_div = 'CFS'
                    )
                  )
              AND r.fetch_id = (
                    SELECT MAX(last.fetch_id) FROM l1a.dart_financial_row last
                    WHERE last.corp_code = r.corp_code AND last.bsns_year = r.bsns_year
                      AND last.reprt_code = r.reprt_code AND last.fs_div = r.fs_div
                  )
            ORDER BY r.corp_code, r.bsns_year, r.reprt_code, r.fs_div, r.sj_div, r.response_pos
        """
        current_key: tuple[str, str, str, str] | None = None
        grouped: list[sqlite3.Row] = []
        written = 0
        def flush(group: list[sqlite3.Row]) -> int:
            if not group:
                return 0
            by_statement = {"BS": [], "IS": [], "CIS": [], "CF": []}
            for item in group:
                by_statement[item["sj_div"]].append(item)
            count = 0
            if by_statement["BS"]:
                count += _derive_one(
                    l1b_conn, by_statement["BS"], mapping, filing_meta,
                    "l1b_dart_fs_bs", _BS_COLUMNS, "BS"
                )
            if by_statement["IS"] or by_statement["CIS"]:
                count += _derive_one(
                    l1b_conn, by_statement["IS"] + by_statement["CIS"], mapping,
                    filing_meta, "l1b_dart_fs_is", _IS_COLUMNS, "IS"
                )
            if by_statement["CF"]:
                count += _derive_one(
                    l1b_conn, by_statement["CF"], mapping, filing_meta,
                    "l1b_dart_fs_cf", _CF_COLUMNS, "CF"
                )
            return count
        for row in l1b_conn.execute(query):
            key = (row["corp_code"], row["bsns_year"], row["reprt_code"], row["fs_div"])
            if current_key is not None and key != current_key:
                written += flush(grouped)
                grouped = []
            current_key = key
            grouped.append(row)
        written += flush(grouped)
        return written
