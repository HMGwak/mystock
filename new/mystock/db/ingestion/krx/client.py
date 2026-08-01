"""KRX OpenAPI client.

Endpoints (verified against the live service):
  GET https://data-dbg.krx.co.kr/svc/apis/sto/stk_bydd_trd   KOSPI
  GET https://data-dbg.krx.co.kr/svc/apis/sto/ksq_bydd_trd   KOSDAQ

Auth is the ``AUTH_KEY`` header; ``basDd`` (YYYYMMDD) is the only parameter and
historical dates work. The response is ``{"OutBlock_1": [rows]}`` with every
cell a string - there is no status/message envelope. A non-trading day returns
an empty list, which is a normal outcome, not an error.

Values are never converted to numbers here. Layer 1a stores what the API sent.

Retries: transport errors and 5xx are retried; 401 raises immediately (an
inactive key will not become active on attempt two) and other 4xx raise
immediately.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal

import httpx

BASE_URL = "https://data-dbg.krx.co.kr/svc/apis"

Market = Literal["KOSPI", "KOSDAQ"]
MARKETS: tuple[Market, ...] = ("KOSPI", "KOSDAQ")

ENDPOINTS: dict[Market, str] = {
    "KOSPI": "sto/stk_bydd_trd",
    "KOSDAQ": "sto/ksq_bydd_trd",
}

# The 15 OutBlock_1 fields, in the order the API returns them.
FIELDS: tuple[str, ...] = (
    "BAS_DD",
    "ISU_CD",
    "ISU_NM",
    "MKT_NM",
    "SECT_TP_NM",
    "TDD_CLSPRC",
    "CMPPREVDD_PRC",
    "FLUC_RT",
    "TDD_OPNPRC",
    "TDD_HGPRC",
    "TDD_LWPRC",
    "ACC_TRDVOL",
    "ACC_TRDVAL",
    "MKTCAP",
    "LIST_SHRS",
)

Row = dict[str, str]


class KrxError(Exception):
    """The KRX OpenAPI call failed."""


class KrxAuthError(KrxError):
    """401: the API key is missing, unapproved, or inactive."""


@dataclass(frozen=True)
class KrxResponse:
    """One KRX call: the parsed rows plus the exact bytes that produced them."""

    market: Market
    bas_dd: date
    endpoint: str
    params: dict[str, str]
    fetched_at: str
    http_status: int
    rows: list[Row]
    body: bytes


def params_for(bas_dd: date) -> dict[str, str]:
    """Request parameters for one trading day."""
    return {"basDd": f"{bas_dd:%Y%m%d}"}


def parse_rows(body: bytes) -> list[Row]:
    """Extract OutBlock_1 records, keeping every field and every value verbatim."""
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        raise KrxError(f"response is not JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise KrxError(f"response is not a JSON object: {type(payload).__name__}")
    records = payload.get("OutBlock_1", [])
    if not isinstance(records, list):
        raise KrxError("OutBlock_1 is not a list")
    return [
        {str(key): "" if value is None else str(value) for key, value in record.items()}
        for record in records
        if isinstance(record, dict)
    ]


class KrxClient:
    """Sequential KRX OpenAPI client (no concurrency by design)."""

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

    def __enter__(self) -> KrxClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def fetch_day(self, market: Market, bas_dd: date) -> KrxResponse:
        """Fetch one market-day. Empty rows on a non-trading day is normal."""
        endpoint = ENDPOINTS[market]
        params = params_for(bas_dd)
        body, http_status = self._get_with_retry(endpoint, params)
        return KrxResponse(
            market=market,
            bas_dd=bas_dd,
            endpoint=endpoint,
            params=params,
            fetched_at=datetime.now(UTC).isoformat(timespec="milliseconds"),
            http_status=http_status,
            rows=parse_rows(body),
            body=body,
        )

    def _get_with_retry(self, endpoint: str, params: dict[str, str]) -> tuple[bytes, int]:
        last_error: Exception | None = None
        for _attempt in range(self._max_attempts):
            try:
                response = self._client.get(endpoint, params=params)
            except httpx.TransportError as exc:
                last_error = exc
                continue
            if response.status_code == 401:
                raise KrxAuthError(
                    f"{endpoint} {params}: 401 Unauthorized -"
                    " the KRX API key is not approved or is inactive"
                )
            if response.status_code >= 500:
                last_error = KrxError(f"HTTP {response.status_code}")
                continue
            if response.status_code != 200:
                raise KrxError(
                    f"{endpoint} {params}: HTTP {response.status_code}:"
                    f" {response.text[:200]}"
                )
            return response.content, response.status_code
        raise KrxError(
            f"{endpoint} {params} failed after {self._max_attempts} attempts: {last_error}"
        ) from last_error
