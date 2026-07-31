"""Normalizer: market raw records -> append-only l1b_market_observation rows.

Input contract: plain ``Mapping[str, str | None]`` records as produced at the
:mod:`mystock.ingestion.market` adapter boundary (pandas never crosses that
boundary, and this module never imports it). Snapshot records carry
code/name/market/close/marcap/stocks and share one ``trade_date`` passed by the
caller; OHLCV records carry a per-row ``date`` plus ``close`` (open/high/low/
volume stay only in the preserved raw file - l1b_market_observation has no columns
for them).

Storage rules (plan todo 9):
- (security_id, trade_date) is append-only: duplicate observations stack,
  ``observed_at`` (+ row id as tiebreak) distinguishes them, and readers take
  the latest. l1b_market_observation is never UPDATEd.
- OHLCV records additionally land in the WIDE l1b_price_daily table (migration
  0003): one row per (security_id, trade_date) with open/high/low/close/volume
  columns, INSERT OR IGNORE (first write wins, never updated). marcap /
  listed_shares are backfilled from the newest l1b_market_observation snapshot
  covering that (security, date) when present, else NULL.
- Values are stored as provided: marcap is NEVER recomputed as close*shares;
  missing/unparseable/negative values become NULL, never 0. Stored text is the
  canonical Decimal form (commas/whitespace stripped, no exponent notation).
- Unknown stock_code (e.g. a new listing) -> security row with corporation_id
  NULL + a flagged warning log.
- Every attempt writes exactly one l1a_normalization_run row keyed by
  (raw_file_id, normalizer_version); re-normalizing the same raw file with the
  same version is a deterministic no-op (the schema UNIQUE constraint backs it).
- After a snapshot load, security.listed_shares_text is refreshed from the
  newest non-NULL shares observation (history stays in l1b_market_observation), so
  ingesting snapshots out of order cannot regress the current-state value.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

from mystock.domain.identifiers import NormalizationRunId, RawFileId, SecurityId

logger = logging.getLogger(__name__)

NORMALIZER_VERSION = "1"
CURRENCY = "KRW"

Record = Mapping[str, str | None]


def _utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class NormalizationResult:
    """Outcome of one normalize call.

    ``skipped=True`` means a l1a_normalization_run already existed for
    (raw_file_id, NORMALIZER_VERSION) and nothing was written; the remaining
    fields are replayed from that run's recorded detail.
    """

    run_id: NormalizationRunId
    outcome: str  # data | no_data (an 'error' outcome raises instead of returning)
    inserted_rows: int
    skipped: bool
    new_security_codes: tuple[str, ...]
    flags: tuple[str, ...]


@dataclass(frozen=True)
class MarketObservation:
    """One l1b_market_observation row with typed values (reader output)."""

    security_id: SecurityId
    trade_date: date
    close: Decimal | None
    market_cap: Decimal | None
    listed_shares: Decimal | None
    currency: str
    observed_at: str


@dataclass(frozen=True)
class _ParsedRow:
    code: str
    trade_date: date
    close: Decimal | None
    market_cap: Decimal | None
    listed_shares: Decimal | None
    name: str | None  # snapshot-only; used when creating an unlinked security
    market: str | None  # snapshot-only
    open: Decimal | None = None  # ohlcv-only; wide l1b_price_daily columns
    high: Decimal | None = None
    low: Decimal | None = None
    volume: Decimal | None = None


# --- parsing / validation ------------------------------------------------------


def _canonical(value: Decimal) -> str:
    """Canonical Decimal TEXT: plain notation, no exponent."""
    return format(value, "f")


def _parse_amount(
    text: str | None, *, code: str, field: str, flags: list[str]
) -> Decimal | None:
    """Parse one numeric cell. Missing -> None; malformed/negative -> None + flag.

    Values are quantities (price, market cap, share count): a negative or
    non-finite source value is malformed input and is never stored or zeroed.
    """
    if text is None:
        return None
    cleaned = text.strip().replace(",", "")
    if not cleaned:
        return None
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        flags.append(f"invalid_{field}:{code}:{text!r}")
        return None
    if not value.is_finite():
        flags.append(f"invalid_{field}:{code}:{text!r}")
        return None
    if value < 0:
        flags.append(f"negative_{field}:{code}:{text!r}")
        return None
    return value


def _text_or_none(text: str | None) -> str | None:
    if text is None:
        return None
    stripped = text.strip()
    return stripped or None


# --- public normalize entry points ----------------------------------------------


def normalize_snapshot(
    conn: sqlite3.Connection,
    raw_file_id: RawFileId,
    trade_date: date,
    records: Iterable[Record],
    *,
    clock: Callable[[], str] = _utcnow,
) -> NormalizationResult:
    """Load one KRX-MARCAP snapshot's records as l1b_market_observation rows.

    All rows share ``trade_date`` (the snapshot's as-of date, known at fetch
    time, not present in the records themselves). Duplicate codes within one
    file keep the first row and flag the rest.
    """
    flags: list[str] = []
    rows: list[_ParsedRow] = []
    seen: set[str] = set()
    record_count = 0
    for record in records:
        record_count += 1
        code = _text_or_none(record.get("code"))
        if code is None:
            flags.append("missing_code")
            continue
        if code in seen:
            flags.append(f"duplicate_row:{code}")
            continue
        seen.add(code)
        close = _parse_amount(record.get("close"), code=code, field="close", flags=flags)
        marcap = _parse_amount(record.get("marcap"), code=code, field="marcap", flags=flags)
        shares = _parse_amount(record.get("stocks"), code=code, field="listed_shares", flags=flags)
        if close is None and marcap is None and shares is None:
            flags.append(f"empty_row:{code}")
            continue
        rows.append(
            _ParsedRow(
                code=code,
                trade_date=trade_date,
                close=close,
                market_cap=marcap,
                listed_shares=shares,
                name=_text_or_none(record.get("name")),
                market=_text_or_none(record.get("market")),
            )
        )
    return _load(
        conn,
        raw_file_id,
        kind="snapshot",
        rows=rows,
        flags=flags,
        record_count=record_count,
        clock=clock,
    )


def normalize_ohlcv(
    conn: sqlite3.Connection,
    raw_file_id: RawFileId,
    code: str,
    records: Iterable[Record],
    *,
    clock: Callable[[], str] = _utcnow,
) -> NormalizationResult:
    """Load one security's OHLCV records (close only) as l1b_market_observation rows.

    Also writes the full OHLCV row into the wide l1b_price_daily table
    (INSERT OR IGNORE: first write wins). ``code`` comes from the fetch
    context (OHLCV records have no code column). Rows with an unparseable
    date or no usable close are skipped + flagged.
    """
    code = code.strip()
    if not code:
        raise ValueError("code must be a non-empty stock code")
    flags: list[str] = []
    rows: list[_ParsedRow] = []
    seen: set[date] = set()
    record_count = 0
    for record in records:
        record_count += 1
        raw_date = (record.get("date") or "").strip()
        try:
            day = date.fromisoformat(raw_date)
        except ValueError:
            flags.append(f"bad_date:{code}:{raw_date!r}")
            continue
        if day in seen:
            flags.append(f"duplicate_row:{code}:{day.isoformat()}")
            continue
        seen.add(day)
        close = _parse_amount(record.get("close"), code=code, field="close", flags=flags)
        if close is None:
            # OHLCV rows carry no marcap/shares, so without close there is
            # nothing to store.
            flags.append(f"empty_row:{code}:{day.isoformat()}")
            continue
        rows.append(
            _ParsedRow(
                code=code,
                trade_date=day,
                close=close,
                market_cap=None,
                listed_shares=None,
                name=None,
                market=None,
                open=_parse_amount(record.get("open"), code=code, field="open", flags=flags),
                high=_parse_amount(record.get("high"), code=code, field="high", flags=flags),
                low=_parse_amount(record.get("low"), code=code, field="low", flags=flags),
                volume=_parse_amount(
                    record.get("volume"), code=code, field="volume", flags=flags
                ),
            )
        )
    return _load(
        conn,
        raw_file_id,
        kind="ohlcv",
        rows=rows,
        flags=flags,
        record_count=record_count,
        clock=clock,
    )


# --- load core --------------------------------------------------------------------


def _load(
    conn: sqlite3.Connection,
    raw_file_id: RawFileId,
    *,
    kind: str,
    rows: list[_ParsedRow],
    flags: list[str],
    record_count: int,
    clock: Callable[[], str],
) -> NormalizationResult:
    existing = conn.execute(
        "SELECT id, outcome, detail_json FROM l1a_normalization_run"
        " WHERE raw_file_id = ? AND normalizer_version = ?",
        (raw_file_id, NORMALIZER_VERSION),
    ).fetchone()
    if existing is not None:
        detail = json.loads(existing[2]) if existing[2] else {}
        logger.info(
            "l1a_raw_file %s already normalized with version %s: no-op",
            raw_file_id,
            NORMALIZER_VERSION,
        )
        return NormalizationResult(
            run_id=NormalizationRunId(existing[0]),
            outcome=existing[1],
            inserted_rows=int(detail.get("inserted", 0)),
            skipped=True,
            new_security_codes=tuple(detail.get("new_securities", [])),
            flags=tuple(detail.get("flags", [])),
        )

    started_at = clock()
    try:
        with conn:
            inserted, new_codes, touched = _apply_rows(conn, rows, observed_at=started_at)
            price_daily_inserted = 0
            if kind == "ohlcv":
                price_daily_inserted = _apply_price_daily(conn, rows, now=started_at)
            if kind == "snapshot":
                _refresh_listed_shares(conn, touched)
            outcome = "data" if inserted else "no_data"
            detail = {
                "kind": kind,
                "records": record_count,
                "inserted": inserted,
                "price_daily_inserted": price_daily_inserted,
                "new_securities": new_codes,
                "flags": flags,
            }
            cursor = conn.execute(
                "INSERT INTO l1a_normalization_run ("
                " raw_file_id, normalizer_version, outcome, detail_json, started_at, finished_at"
                " ) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    raw_file_id,
                    NORMALIZER_VERSION,
                    outcome,
                    json.dumps(detail, ensure_ascii=False),
                    started_at,
                    clock(),
                ),
            )
            run_id = NormalizationRunId(cursor.lastrowid)
    except Exception as exc:
        logger.exception("normalization failed for raw_file_id=%s", raw_file_id)
        with conn:
            conn.execute(
                "INSERT INTO l1a_normalization_run ("
                " raw_file_id, normalizer_version, outcome, detail_json, started_at, finished_at"
                " ) VALUES (?, ?, 'error', ?, ?, ?)",
                (
                    raw_file_id,
                    NORMALIZER_VERSION,
                    json.dumps(
                        {"kind": kind, "error": f"{type(exc).__name__}: {exc}"},
                        ensure_ascii=False,
                    ),
                    started_at,
                    clock(),
                ),
            )
        raise
    for flag in flags:
        logger.warning("normalization flag: %s", flag)
    return NormalizationResult(
        run_id=run_id,
        outcome=outcome,
        inserted_rows=inserted,
        skipped=False,
        new_security_codes=tuple(new_codes),
        flags=tuple(flags),
    )


def _apply_rows(
    conn: sqlite3.Connection, rows: list[_ParsedRow], *, observed_at: str
) -> tuple[int, list[str], set[int]]:
    """Insert observations (append-only). Returns (inserted, new codes, touched ids)."""
    cache: dict[str, int] = {}
    new_codes: list[str] = []
    touched: set[int] = set()
    for row in rows:
        security_id = _security_id_for(
            conn, row, cache=cache, new_codes=new_codes, now=observed_at
        )
        conn.execute(
            "INSERT INTO l1b_market_observation ("
            " security_id, trade_date, close_text, market_cap_text, listed_shares_text,"
            " currency, observed_at"
            " ) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                security_id,
                row.trade_date.isoformat(),
                _canonical(row.close) if row.close is not None else None,
                _canonical(row.market_cap) if row.market_cap is not None else None,
                _canonical(row.listed_shares) if row.listed_shares is not None else None,
                CURRENCY,
                observed_at,
            ),
        )
        touched.add(security_id)
    return len(rows), new_codes, touched


def _apply_price_daily(conn: sqlite3.Connection, rows: list[_ParsedRow], *, now: str) -> int:
    """Insert OHLCV rows into the wide l1b_price_daily table (first write wins).

    marcap/listed_shares are backfilled from the newest l1b_market_observation
    covering the same (security, date) when a snapshot exists (today's
    snapshot is normalized before OHLCV in the CLI flow); historical dates
    keep NULL. amount stays NULL until a source provides it.
    """
    inserted = 0
    for row in rows:
        security_id = conn.execute(
            "SELECT id FROM l1b_security WHERE stock_code = ?", (row.code,)
        ).fetchone()[0]
        snapshot = conn.execute(
            "SELECT ("
            " SELECT market_cap_text FROM l1b_market_observation"
            " WHERE security_id = ? AND trade_date = ? AND market_cap_text IS NOT NULL"
            " ORDER BY observed_at DESC, id DESC LIMIT 1"
            " ), ("
            " SELECT listed_shares_text FROM l1b_market_observation"
            " WHERE security_id = ? AND trade_date = ? AND listed_shares_text IS NOT NULL"
            " ORDER BY observed_at DESC, id DESC LIMIT 1"
            " )",
            (
                security_id,
                row.trade_date.isoformat(),
                security_id,
                row.trade_date.isoformat(),
            ),
        ).fetchone()
        cursor = conn.execute(
            "INSERT OR IGNORE INTO l1b_price_daily ("
            " security_id, trade_date, open_text, high_text, low_text, close_text,"
            " volume_text, amount_text, marcap_text, listed_shares_text, source,"
            " first_ingested_at"
            " ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, 'fdr', ?)",
            (
                security_id,
                row.trade_date.isoformat(),
                _canonical(row.open) if row.open is not None else None,
                _canonical(row.high) if row.high is not None else None,
                _canonical(row.low) if row.low is not None else None,
                _canonical(row.close) if row.close is not None else None,
                _canonical(row.volume) if row.volume is not None else None,
                snapshot[0],
                snapshot[1],
                now,
            ),
        )
        inserted += cursor.rowcount
    return inserted


def _security_id_for(
    conn: sqlite3.Connection,
    row: _ParsedRow,
    *,
    cache: dict[str, int],
    new_codes: list[str],
    now: str,
) -> int:
    """Resolve stock_code -> security id; create an unlinked security if unknown."""
    if row.code in cache:
        return cache[row.code]
    found = conn.execute(
        "SELECT id FROM l1b_security WHERE stock_code = ?", (row.code,)
    ).fetchone()
    if found is not None:
        security_id: int = found[0]
    else:
        cursor = conn.execute(
            "INSERT INTO l1b_security ("
            " corporation_id, stock_code, security_name, market, listed_shares_text, created_at"
            " ) VALUES (NULL, ?, ?, ?, NULL, ?)",
            (row.code, row.name or row.code, row.market, now),
        )
        security_id = cursor.lastrowid
        new_codes.append(row.code)
        logger.warning(
            "unknown stock_code %s: created security id=%s with corporation_id NULL",
            row.code,
            security_id,
        )
    cache[row.code] = security_id
    return security_id


def _refresh_listed_shares(conn: sqlite3.Connection, security_ids: set[int]) -> None:
    """Reflect the newest non-NULL shares observation onto security current state.

    Pure function of the append-only l1b_market_observation table: deterministic
    regardless of the order snapshots were ingested in.
    """
    for security_id in security_ids:
        conn.execute(
            "UPDATE l1b_security SET listed_shares_text = ("
            " SELECT listed_shares_text FROM l1b_market_observation"
            " WHERE security_id = ? AND listed_shares_text IS NOT NULL"
            " ORDER BY trade_date DESC, observed_at DESC, id DESC LIMIT 1"
            " ) WHERE id = ?",
            (security_id, security_id),
        )


# --- readers ----------------------------------------------------------------------


def _observation_from_row(row: tuple) -> MarketObservation:
    return MarketObservation(
        security_id=SecurityId(row[0]),
        trade_date=date.fromisoformat(row[1]),
        close=Decimal(row[2]) if row[2] is not None else None,
        market_cap=Decimal(row[3]) if row[3] is not None else None,
        listed_shares=Decimal(row[4]) if row[4] is not None else None,
        currency=row[5],
        observed_at=row[6],
    )


def latest_observation(
    conn: sqlite3.Connection, security_id: SecurityId, trade_date: date
) -> MarketObservation | None:
    """Canonical dedup reader: for one (security, date), the newest observed_at wins."""
    row = conn.execute(
        "SELECT security_id, trade_date, close_text, market_cap_text, listed_shares_text,"
        " currency, observed_at FROM l1b_market_observation"
        " WHERE security_id = ? AND trade_date = ?"
        " ORDER BY observed_at DESC, id DESC LIMIT 1",
        (security_id, trade_date.isoformat()),
    ).fetchone()
    return _observation_from_row(row) if row is not None else None


def most_recent_observation(
    conn: sqlite3.Connection, security_id: SecurityId
) -> MarketObservation | None:
    """The observation with the latest trade_date (deduped by observed_at)."""
    row = conn.execute(
        "SELECT security_id, trade_date, close_text, market_cap_text, listed_shares_text,"
        " currency, observed_at FROM l1b_market_observation"
        " WHERE security_id = ?"
        " ORDER BY trade_date DESC, observed_at DESC, id DESC LIMIT 1",
        (security_id,),
    ).fetchone()
    return _observation_from_row(row) if row is not None else None
