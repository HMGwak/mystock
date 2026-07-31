"""Market data adapter: FinanceDataReader implementation of the KrxClient Protocol.

pykrx is deliberately NOT used (KRX endpoints require credentials - probe
confirmed). FinanceDataReader (FDR) is scraping-based, so calls are retried
(up to ``max_attempts``) before raising :class:`MarketSourceError`.

pandas containment rule: DataFrames exist ONLY inside this module. Everything
crossing the adapter boundary is plain ``dict[str, str | None]`` records with
Decimal-ready text values (NaN/empty cells become None, never zero).

Raw preservation: each fetch's DataFrame is serialized to CSV (utf-8), the
pre-gzip bytes are sha256-hashed, the gzip file is written under
``data/l1_raw/market/``, and a ``l1a_raw_file`` row (source='market',
storage_codec='gzip') is registered in the same flow. The file is written
first; if the DB insert fails the file is removed so disk and DB stay
consistent.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

import FinanceDataReader as fdr
import pandas as pd

from mystock.domain.identifiers import RawFileId
from mystock.storage.database import stored_path_text

KST = ZoneInfo("Asia/Seoul")
SNAPSHOT_MARKET = "KRX-MARCAP"

# Public record key -> FDR DataFrame column. Keys are the stable contract the
# rest of the app consumes; FDR column names are an upstream detail.
_SNAPSHOT_COLUMNS: dict[str, str] = {
    "code": "Code",
    "name": "Name",
    "market": "Market",
    "dept": "Dept",
    "close": "Close",
    "marcap": "Marcap",
    "stocks": "Stocks",
}
_OHLCV_COLUMNS: dict[str, str] = {
    "open": "Open",
    "high": "High",
    "low": "Low",
    "close": "Close",
    "volume": "Volume",
    "change": "Change",
}

MarketRecord = dict[str, str | None]


class MarketSourceError(Exception):
    """The upstream market data source failed after all retry attempts."""


@dataclass(frozen=True)
class MarketFetch:
    """Result of one upstream call: converted records + the raw CSV payload.

    ``csv_bytes`` are the utf-8 CSV serialization of the DataFrame exactly as
    received (pre-compression); ``records`` are the plain-dict conversion that
    downstream layers consume (no pandas objects).
    """

    endpoint: str
    request_fingerprint: str
    request_json: str
    requested_at: str
    received_at: str
    records: list[MarketRecord]
    csv_bytes: bytes


class KrxClient(Protocol):
    """Market data source contract (design-advisory section 6)."""

    def fetch_snapshot(self, as_of: date | None = None) -> MarketFetch: ...

    def fetch_ohlcv(self, code: str, start: date, end: date) -> MarketFetch: ...


def _utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _cell_text(value: object) -> str | None:
    """Convert one DataFrame cell to a Decimal-ready string; NaN/NA -> None."""
    if value is None:
        return None
    if pd.isna(value):
        return None
    if isinstance(value, float) and value.is_integer():
        # numpy float64 subclasses float; avoid "207000.0" for integral cells.
        return str(int(value))
    return str(value)


def _index_date_text(value: object) -> str | None:
    """Convert a DataFrame index value (Date index) to an ISO date string."""
    if value is None or pd.isna(value):
        return None
    if isinstance(value, pd.Timestamp | datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _frame_to_records(
    df: pd.DataFrame, mapping: dict[str, str], *, date_from_index: bool = False
) -> list[MarketRecord]:
    """Convert a DataFrame to plain dict records at the adapter boundary.

    Missing columns degrade to None for every row (malformed upstream input is
    represented, never guessed); NaN cells become None.
    """
    columns: dict[str, pd.Series | None] = {
        key: df[col] if col in df.columns else None for key, col in mapping.items()
    }
    records: list[MarketRecord] = []
    for i in range(len(df)):
        record: MarketRecord = {}
        if date_from_index:
            record["date"] = _index_date_text(df.index[i])
        for key, series in columns.items():
            record[key] = _cell_text(series.iloc[i]) if series is not None else None
        records.append(record)
    return records


class FdrClient:
    """KrxClient backed by FinanceDataReader.

    Retries each call up to ``max_attempts`` times (FDR scrapes KRX/Naver and
    fails intermittently); after the last attempt raises MarketSourceError.
    ``sleep`` is injectable so tests never wait on real time.
    """

    def __init__(
        self,
        *,
        max_attempts: int = 3,
        retry_delay_seconds: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        self._max_attempts = max_attempts
        self._retry_delay = retry_delay_seconds
        self._sleep = sleep

    def fetch_snapshot(self, as_of: date | None = None) -> MarketFetch:
        """Fetch the KRX-MARCAP listing snapshot (close/marcap/listed shares)."""
        trade_date = as_of or datetime.now(KST).date()
        endpoint = f"fdr.StockListing({SNAPSHOT_MARKET})"
        requested_at = _utcnow()
        # fdr.StockListing is looked up at call time so tests can monkeypatch it.
        df = self._call_with_retry(lambda: fdr.StockListing(SNAPSHOT_MARKET), endpoint)
        received_at = _utcnow()
        return MarketFetch(
            endpoint=endpoint,
            request_fingerprint=f"marcap:{trade_date.isoformat()}",
            request_json=json.dumps({"market": SNAPSHOT_MARKET, "as_of": trade_date.isoformat()}),
            requested_at=requested_at,
            received_at=received_at,
            records=_frame_to_records(df, _SNAPSHOT_COLUMNS),
            csv_bytes=df.to_csv(index=False).encode("utf-8"),
        )

    def fetch_ohlcv(self, code: str, start: date, end: date) -> MarketFetch:
        """Fetch daily OHLCV for one 6-char stock code over [start, end]."""
        endpoint = "fdr.DataReader"
        requested_at = _utcnow()
        df = self._call_with_retry(
            lambda: fdr.DataReader(code, start.isoformat(), end.isoformat()), endpoint
        )
        received_at = _utcnow()
        return MarketFetch(
            endpoint=endpoint,
            request_fingerprint=f"ohlcv:{code}:{start.isoformat()}:{end.isoformat()}",
            request_json=json.dumps(
                {"code": code, "start": start.isoformat(), "end": end.isoformat()}
            ),
            requested_at=requested_at,
            received_at=received_at,
            records=_frame_to_records(df, _OHLCV_COLUMNS, date_from_index=True),
            csv_bytes=df.to_csv(index_label="Date").encode("utf-8"),
        )

    def _call_with_retry(
        self, thunk: Callable[[], pd.DataFrame], label: str
    ) -> pd.DataFrame:
        last_error: Exception | None = None
        for attempt in range(1, self._max_attempts + 1):
            try:
                return thunk()
            except Exception as exc:  # scraping failures vary; retry any of them
                last_error = exc
                if attempt < self._max_attempts:
                    self._sleep(self._retry_delay * attempt)
        raise MarketSourceError(
            f"{label} failed after {self._max_attempts} attempts: {last_error}"
        ) from last_error


def snapshot_file_path(snapshots_dir: Path, trade_date: date) -> Path:
    """Raw snapshot path rule: <snapshots_dir>/marcap_<YYYY-MM-DD>.csv.gz."""
    return snapshots_dir / f"marcap_{trade_date.isoformat()}.csv.gz"


def ohlcv_file_path(ohlcv_dir: Path, code: str, start: date) -> Path:
    """Raw OHLCV path rule: <ohlcv_dir>/<code>_<yyyymm of start>.csv.gz."""
    return ohlcv_dir / f"{code}_{start:%Y%m}.csv.gz"


def persist_fetch(
    conn: sqlite3.Connection,
    fetch: MarketFetch,
    *,
    file_path: Path,
    kind: str,
    data_root: Path | None = None,
) -> RawFileId:
    """Write the gzip raw file and register l1a_ingestion_run + l1a_raw_file rows.

    File first, then one DB transaction; if the transaction fails the file is
    removed so no unregistered raw bytes are left behind. payload_sha256 is
    over the pre-gzip bytes.
    """
    file_path = Path(file_path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(gzip.compress(fetch.csv_bytes, mtime=0))
    digest = hashlib.sha256(fetch.csv_bytes).hexdigest()
    try:
        with conn:
            cursor = conn.execute(
                "INSERT INTO l1a_ingestion_run (source, kind, started_at, finished_at, outcome)"
                " VALUES ('market', ?, ?, ?, 'complete')",
                (kind, fetch.requested_at, fetch.received_at),
            )
            run_id = cursor.lastrowid
            cursor = conn.execute(
                "INSERT INTO l1a_raw_file ("
                " ingestion_run_id, source, endpoint, request_fingerprint,"
                " revision_token, request_json, requested_at, received_at, http_status,"
                " vendor_status, vendor_message, storage_codec, file_path, payload_sha256"
                " ) VALUES (?, 'market', ?, ?, NULL, ?, ?, ?, 200, NULL, NULL, 'gzip', ?, ?)",
                (
                    run_id,
                    fetch.endpoint,
                    fetch.request_fingerprint,
                    fetch.request_json,
                    fetch.requested_at,
                    fetch.received_at,
                    stored_path_text(file_path, data_root),
                    digest,
                ),
            )
    except Exception:
        file_path.unlink(missing_ok=True)
        raise
    return RawFileId(cursor.lastrowid)


def ingest_snapshot(
    conn: sqlite3.Connection,
    client: KrxClient,
    snapshots_dir: Path,
    as_of: date | None = None,
) -> RawFileId:
    """Fetch the MARCAP snapshot and preserve it under the snapshots dir."""
    trade_date = as_of or datetime.now(KST).date()
    fetch = client.fetch_snapshot(as_of=trade_date)
    return persist_fetch(
        conn, fetch, file_path=snapshot_file_path(snapshots_dir, trade_date), kind="snapshot"
    )


def ingest_ohlcv(
    conn: sqlite3.Connection,
    client: KrxClient,
    ohlcv_dir: Path,
    code: str,
    start: date,
    end: date,
) -> RawFileId:
    """Fetch one month of OHLCV for a code and preserve it under the ohlcv dir."""
    fetch = client.fetch_ohlcv(code, start, end)
    return persist_fetch(
        conn, fetch, file_path=ohlcv_file_path(ohlcv_dir, code, start), kind="ohlcv"
    )
