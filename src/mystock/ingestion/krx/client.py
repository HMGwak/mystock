"""KRX OpenAPI client and response types.

Endpoints (verified 2026-07-31 against the live service):
- GET https://data-dbg.krx.co.kr/svc/apis/sto/stk_bydd_trd  (KOSPI)
- GET https://data-dbg.krx.co.kr/svc/apis/sto/ksq_bydd_trd  (KOSDAQ)

Auth is the ``AUTH_KEY`` request header; the only parameter is ``basDd``
(YYYYMMDD, any trading day - historical dates work). The response is JSON
``{"OutBlock_1": [rows]}`` with string cells (numeric values are kept
verbatim as text - this module never converts them to numbers). A 401
``{"respMsg": "Unauthorized API Call"}`` means the key is not approved or
inactive.

Retry policy: transport errors and 5xx are retried up to ``max_attempts``
times; 401 raises :class:`KrxAuthError` immediately (retrying an inactive key
is pointless) and other 4xx raise :class:`KrxApiError` immediately.

pandas containment rule: this module is pandas-free; rows cross the adapter
boundary as plain ``dict[str, str]``.

Raw preservation: the response JSON bytes are gzip-compressed under
``data/l1_raw/market/krx_openapi/<MARKET>_<yyyymmdd>.json.gz`` (sha256 over
the pre-gzip bytes) and registered as a l1a_raw_file row with source='krx'.
The file is written first; on DB failure it is removed, matching
:mod:`mystock.ingestion.market`.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal

import httpx

from mystock.domain.identifiers import RawFileId
from mystock.storage.database import stored_path_text

BASE_URL = "https://data-dbg.krx.co.kr/svc/apis"
_ENDPOINTS: dict[str, str] = {
    "KOSPI": "sto/stk_bydd_trd",
    "KOSDAQ": "sto/ksq_bydd_trd",
}
Market = Literal["KOSPI", "KOSDAQ"]
MARKETS: tuple[Market, ...] = ("KOSPI", "KOSDAQ")

KrxRow = dict[str, str]


class KrxApiError(Exception):
    """The KRX OpenAPI call failed (after retries where applicable)."""


class KrxAuthError(KrxApiError):
    """401 Unauthorized: the API key is missing, unapproved, or inactive."""


def _utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def request_fingerprint(market: Market, bas_dd: date) -> str:
    """Stable dedup key: one per (market, trading day)."""
    return f"krx:bydd:{market}:{bas_dd:%Y%m%d}"


@dataclass(frozen=True)
class KrxFetch:
    """Result of one KRX OpenAPI call: parsed rows + the raw JSON payload.

    ``payload_bytes`` are the exact response body (pre-compression);
    ``rows`` are the parsed OutBlock_1 dicts with text values verbatim.
    """

    market: Market
    bas_dd: date
    endpoint: str
    request_fingerprint: str
    request_json: str
    requested_at: str
    received_at: str
    rows: list[KrxRow]
    payload_bytes: bytes


class KrxOpenApiClient:
    """KRX OpenAPI client (httpx; sequential - no concurrency by design)."""

    def __init__(
        self,
        api_key: str,
        *,
        timeout_seconds: float = 30.0,
        max_attempts: int = 3,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not api_key.strip():
            raise ValueError("api_key must be a non-empty string")
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        self._max_attempts = max_attempts
        self._client = httpx.Client(
            base_url=BASE_URL,
            headers={"AUTH_KEY": api_key},
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> KrxOpenApiClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def fetch_bydd(self, market: Market, bas_dd: date) -> KrxFetch:
        """Fetch one trading day for one market; empty rows on non-trading days."""
        endpoint = _ENDPOINTS[market]
        requested_at = _utcnow()
        payload = self._get_with_retry(endpoint, bas_dd)
        received_at = _utcnow()
        try:
            body = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise KrxApiError(
                f"{endpoint} basDd={bas_dd:%Y%m%d}: response is not JSON: {exc}"
            ) from exc
        rows_raw = body.get("OutBlock_1", []) if isinstance(body, dict) else []
        if not isinstance(rows_raw, list):
            raise KrxApiError(
                f"{endpoint} basDd={bas_dd:%Y%m%d}: OutBlock_1 is not a list"
            )
        rows: list[KrxRow] = [
            {str(key): "" if value is None else str(value) for key, value in row.items()}
            for row in rows_raw
            if isinstance(row, dict)
        ]
        return KrxFetch(
            market=market,
            bas_dd=bas_dd,
            endpoint=f"krx.{endpoint}",
            request_fingerprint=request_fingerprint(market, bas_dd),
            request_json=json.dumps({"basDd": f"{bas_dd:%Y%m%d}"}),
            requested_at=requested_at,
            received_at=received_at,
            rows=rows,
            payload_bytes=payload,
        )

    def _get_with_retry(self, endpoint: str, bas_dd: date) -> bytes:
        params = {"basDd": f"{bas_dd:%Y%m%d}"}
        last_error: Exception | None = None
        for _attempt in range(1, self._max_attempts + 1):
            try:
                response = self._client.get(endpoint, params=params)
            except httpx.TransportError as exc:
                last_error = exc
                continue
            if response.status_code == 401:
                raise KrxAuthError(
                    f"{endpoint} basDd={params['basDd']}: 401 Unauthorized -"
                    " KRX API key is not approved or inactive"
                )
            if response.status_code >= 500:
                last_error = KrxApiError(f"HTTP {response.status_code}")
                continue
            if response.status_code != 200:
                raise KrxApiError(
                    f"{endpoint} basDd={params['basDd']}: HTTP {response.status_code}:"
                    f" {response.text[:200]}"
                )
            return response.content
        raise KrxApiError(
            f"{endpoint} basDd={params['basDd']} failed after"
            f" {self._max_attempts} attempts: {last_error}"
        ) from last_error


# --- raw preservation -----------------------------------------------------------


def krx_file_path(krx_dir: Path, market: Market, bas_dd: date) -> Path:
    """Raw path rule: <krx_dir>/<MARKET>_<yyyymmdd>.json.gz."""
    return krx_dir / f"{market}_{bas_dd:%Y%m%d}.json.gz"


def persist_krx_fetch(
    conn: sqlite3.Connection,
    fetch: KrxFetch,
    *,
    file_path: Path,
    data_root: Path | None = None,
) -> RawFileId:
    """Write the gzip raw file and register l1a_ingestion_run + l1a_raw_file rows.

    Same discipline as :func:`mystock.ingestion.market.persist_fetch`, with
    source='krx' and kind='bydd'. payload_sha256 is over the pre-gzip bytes.
    """
    file_path = Path(file_path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(gzip.compress(fetch.payload_bytes, mtime=0))
    digest = hashlib.sha256(fetch.payload_bytes).hexdigest()
    try:
        with conn:
            cursor = conn.execute(
                "INSERT INTO l1a_ingestion_run (source, kind, started_at, finished_at, outcome)"
                " VALUES ('krx', 'bydd', ?, ?, 'complete')",
                (fetch.requested_at, fetch.received_at),
            )
            run_id = cursor.lastrowid
            cursor = conn.execute(
                "INSERT INTO l1a_raw_file ("
                " ingestion_run_id, source, endpoint, request_fingerprint,"
                " revision_token, request_json, requested_at, received_at, http_status,"
                " vendor_status, vendor_message, storage_codec, file_path, payload_sha256"
                " ) VALUES (?, 'krx', ?, ?, NULL, ?, ?, ?, 200, NULL, NULL, 'gzip', ?, ?)",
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
    row_id = cursor.lastrowid
    if row_id is None:
        raise KrxApiError("SQLite did not return a raw_file id")
    return RawFileId(row_id)


def ingested_fingerprints(conn: sqlite3.Connection) -> set[str]:
    """All KRX request fingerprints already preserved (the resume cache)."""
    return {
        row[0]
        for row in conn.execute(
            "SELECT request_fingerprint FROM l1a_raw_file WHERE source = 'krx'"
        )
    }
