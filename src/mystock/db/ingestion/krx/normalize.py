"""Normalizer: KRX OpenAPI bydd rows -> the wide l1b_price_daily table.

Input contract: plain ``Mapping[str, str]`` row dicts as produced by
:meth:`mystock.db.ingestion.krx.client.KrxOpenApiClient.fetch_bydd` (pandas-free;
numeric values stay verbatim text, exactly as the API returned them).

Security matching: ``ISU_CD`` ends with (or contains) the 6-char stock_code.
Real responses carry full ISINs (e.g. ``KR7005930003`` for 005930); suffix is
checked first, then any 6-char window, matched against known l1b_security
codes (leading-zero codes match verbatim - no integer conversion anywhere).
Rows with no known code are skipped and flagged.

Write rules (defensive upsert; normal resume never revisits an already-normalized
raw file, so the EXISTING branch below is not expected to fire in practice):
- MISSING (security_id, trade_date): INSERT the full row with source='krx'
  (open/high/low/close/volume/amount/marcap/listed_shares).
- EXISTING row: NULL-FILL ONLY - UPDATE sets marcap_text / listed_shares_text /
  amount_text (and open/high/low where the existing column IS NULL)
  exclusively onto NULL columns; non-NULL values are never overwritten and the
  existing row's ``source`` is left untouched.

Every attempt writes exactly one l1a_normalization_run row keyed by
(raw_file_id, NORMALIZER_VERSION); re-normalizing the same raw file with the
same version is a deterministic no-op.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime

from mystock.domain.identifiers import NormalizationRunId, RawFileId

logger = logging.getLogger(__name__)

NORMALIZER_VERSION = "krx-1"

# KRX field -> l1b_price_daily column (values stored verbatim as text).
_FIELD_MAP: dict[str, str] = {
    "TDD_OPNPRC": "open_text",
    "TDD_HGPRC": "high_text",
    "TDD_LWPRC": "low_text",
    "TDD_CLSPRC": "close_text",
    "ACC_TRDVOL": "volume_text",
    "ACC_TRDVAL": "amount_text",
    "MKTCAP": "marcap_text",
    "LIST_SHRS": "listed_shares_text",
}
# Columns eligible for the NULL-fill UPDATE on pre-existing rows.
_NULL_FILL_COLUMNS: tuple[str, ...] = (
    "marcap_text",
    "listed_shares_text",
    "amount_text",
    "open_text",
    "high_text",
    "low_text",
)

Row = Mapping[str, str]


def _utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class KrxNormalizationResult:
    """Outcome of one KRX normalize call (``skipped`` = replayed prior run)."""

    run_id: NormalizationRunId
    outcome: str  # data | no_data
    inserted_rows: int
    null_filled_rows: int
    skipped: bool
    flags: tuple[str, ...]


def _text(value: str | None) -> str | None:
    """Verbatim cell text; empty / '-' placeholders become None (never 0)."""
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped and stripped != "-" else None


def _match_stock_code(isu_cd: str, known_codes: set[str]) -> str | None:
    """Resolve ISU_CD -> 6-char stock_code (suffix first, then any window)."""
    cleaned = isu_cd.strip()
    if len(cleaned) < 6:
        return None
    if cleaned[-6:] in known_codes:
        return cleaned[-6:]
    for start in range(len(cleaned) - 5):
        candidate = cleaned[start : start + 6]
        if candidate in known_codes:
            return candidate
    return None


def normalize_krx_bydd(
    conn: sqlite3.Connection,
    raw_file_id: RawFileId,
    trade_date: date,
    rows: Iterable[Row],
    *,
    clock: Callable[[], str] = _utcnow,
) -> KrxNormalizationResult:
    """Load one market-day's KRX rows into l1b_price_daily (insert + NULL-fill)."""
    existing_run = conn.execute(
        "SELECT id, outcome, detail_json FROM l1a_normalization_run"
        " WHERE raw_file_id = ? AND normalizer_version = ?",
        (raw_file_id, NORMALIZER_VERSION),
    ).fetchone()
    if existing_run is not None:
        detail = json.loads(existing_run[2]) if existing_run[2] else {}
        logger.info(
            "l1a_raw_file %s already normalized with version %s: no-op",
            raw_file_id,
            NORMALIZER_VERSION,
        )
        return KrxNormalizationResult(
            run_id=NormalizationRunId(existing_run[0]),
            outcome=existing_run[1],
            inserted_rows=int(detail.get("inserted", 0)),
            null_filled_rows=int(detail.get("null_filled", 0)),
            skipped=True,
            flags=tuple(detail.get("flags", [])),
        )

    known: dict[str, int] = {
        code: security_id
        for security_id, code in conn.execute("SELECT id, stock_code FROM l1b_security")
    }
    flags: list[str] = []
    parsed: list[tuple[int, dict[str, str | None]]] = []
    seen: set[int] = set()
    record_count = 0
    for row in rows:
        record_count += 1
        isu_cd = row.get("ISU_CD", "")
        code = _match_stock_code(isu_cd, set(known))
        if code is None:
            flags.append(f"unknown_isu_cd:{isu_cd!r}")
            continue
        security_id = known[code]
        if security_id in seen:
            flags.append(f"duplicate_row:{code}")
            continue
        seen.add(security_id)
        parsed.append(
            (security_id, {column: _text(row.get(field)) for field, column in _FIELD_MAP.items()})
        )

    started_at = clock()
    try:
        with conn:
            inserted = null_filled = 0
            for security_id, values in parsed:
                outcome = _upsert_price_daily(
                    conn, security_id, trade_date, values, now=started_at
                )
                inserted += outcome == "inserted"
                null_filled += outcome == "null_filled"
            result_outcome = "data" if inserted or null_filled else "no_data"
            detail = {
                "kind": "krx_bydd",
                "records": record_count,
                "inserted": inserted,
                "null_filled": null_filled,
                "flags": flags,
            }
            cursor = conn.execute(
                "INSERT INTO l1a_normalization_run ("
                " raw_file_id, normalizer_version, outcome, detail_json, started_at, finished_at"
                " ) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    raw_file_id,
                    NORMALIZER_VERSION,
                    result_outcome,
                    json.dumps(detail, ensure_ascii=False),
                    started_at,
                    clock(),
                ),
            )
            inserted_run_id = cursor.lastrowid
            if inserted_run_id is None:
                raise RuntimeError("SQLite did not return a normalization run id")
            run_id = NormalizationRunId(inserted_run_id)
    except Exception as exc:
        logger.exception("krx normalization failed for raw_file_id=%s", raw_file_id)
        with conn:
            conn.execute(
                "INSERT INTO l1a_normalization_run ("
                " raw_file_id, normalizer_version, outcome, detail_json, started_at, finished_at"
                " ) VALUES (?, ?, 'error', ?, ?, ?)",
                (
                    raw_file_id,
                    NORMALIZER_VERSION,
                    json.dumps(
                        {"kind": "krx_bydd", "error": f"{type(exc).__name__}: {exc}"},
                        ensure_ascii=False,
                    ),
                    started_at,
                    clock(),
                ),
            )
        raise
    for flag in flags:
        logger.warning("krx normalization flag: %s", flag)
    return KrxNormalizationResult(
        run_id=run_id,
        outcome=result_outcome,
        inserted_rows=inserted,
        null_filled_rows=null_filled,
        skipped=False,
        flags=tuple(flags),
    )


def _upsert_price_daily(
    conn: sqlite3.Connection,
    security_id: int,
    trade_date: date,
    values: dict[str, str | None],
    *,
    now: str,
) -> str:
    """Insert a new row (source='krx') or NULL-fill an existing one. Never overwrites."""
    existing = conn.execute(
        "SELECT marcap_text, listed_shares_text, amount_text, open_text, high_text, low_text"
        " FROM l1b_price_daily WHERE security_id = ? AND trade_date = ?",
        (security_id, trade_date.isoformat()),
    ).fetchone()
    if existing is None:
        conn.execute(
            "INSERT INTO l1b_price_daily ("
            " security_id, trade_date, open_text, high_text, low_text, close_text,"
            " volume_text, amount_text, marcap_text, listed_shares_text, source,"
            " first_ingested_at"
            " ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'krx', ?)",
            (
                security_id,
                trade_date.isoformat(),
                values["open_text"],
                values["high_text"],
                values["low_text"],
                values["close_text"],
                values["volume_text"],
                values["amount_text"],
                values["marcap_text"],
                values["listed_shares_text"],
                now,
            ),
        )
        return "inserted"
    # NULL-fill only: documented exception to first-write-wins - UPDATE targets
    # exclusively columns that are currently NULL, with non-NULL new values.
    current = dict(zip(_NULL_FILL_COLUMNS, existing, strict=True))
    assignments = {
        column: values[column]
        for column in _NULL_FILL_COLUMNS
        if current[column] is None and values[column] is not None
    }
    if not assignments:
        return "unchanged"
    set_clause = ", ".join(f"{column} = ?" for column in assignments)
    conn.execute(
        f"UPDATE l1b_price_daily SET {set_clause}"
        " WHERE security_id = ? AND trade_date = ?",
        (*assignments.values(), security_id, trade_date.isoformat()),
    )
    return "null_filled"
