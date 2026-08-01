"""DART OpenAPI client.

Base: https://opendart.fss.or.kr/api/. Auth is the ``crtfc_key`` query param on
every call. Endpoints implemented here:

  corpCode.xml            ZIP containing one CORPCODE.xml (all listed +
                           unlisted corporations, ~118k entries)
  company.json             one corporation's profile
  fnlttSinglAcntAll.json    one report's full account-value list

``list.json`` (filing discovery) is not implemented yet - it has never been
fetched for real, so its shape is code-inferred only (see layer1a.sql).

Every JSON endpoint shares an envelope: ``status``/``message`` always present,
``list`` present only on status 000. Status 013 means "no data" - a normal
outcome, not an error. Values are never converted to numbers here; Layer 1a
stores exactly what the API sent.
"""

from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO
from typing import Any, Literal
from xml.etree import ElementTree

import httpx

BASE_URL = "https://opendart.fss.or.kr/api"

ReportCode = Literal["11013", "11012", "11014", "11011"]  # 1Q/half/3Q/annual
FsDiv = Literal["CFS", "OFS"]  # consolidated / separate

CORP_FIELDS: tuple[str, ...] = (
    "corp_code",
    "corp_name",
    "corp_eng_name",
    "stock_code",
    "modify_date",
)

COMPANY_FIELDS: tuple[str, ...] = (
    "corp_code",
    "corp_name",
    "corp_name_eng",
    "stock_name",
    "stock_code",
    "ceo_nm",
    "corp_cls",
    "jurir_no",
    "bizr_no",
    "adres",
    "hm_url",
    "ir_url",
    "phn_no",
    "fax_no",
    "induty_code",
    "est_dt",
    "acc_mt",
)

FINANCIAL_FIELDS: tuple[str, ...] = (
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

Row = dict[str, str]


class DartError(Exception):
    """A DART OpenAPI call failed."""


class DartQuotaExhausted(DartError):
    """Envelope status 020: today's call quota is used up."""


def _utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _text_fields(record: dict[str, Any], fields: tuple[str, ...]) -> Row:
    """Every field as a string, missing keys as an absent dict key (-> NULL)."""
    out: Row = {}
    for field in fields:
        if field in record:
            value = record[field]
            out[field] = "" if value is None else str(value)
    return out


@dataclass(frozen=True)
class DartEnvelope:
    """One JSON call's outcome: envelope status/message plus parsed rows."""

    endpoint: str
    params: dict[str, str]
    fetched_at: str
    http_status: int
    api_status: str | None
    api_message: str | None
    rows: list[Row]
    body: bytes


@dataclass(frozen=True)
class CorpListResponse:
    """One corpCode.xml call: parsed entries plus the exact zip bytes."""

    fetched_at: str
    http_status: int
    entries: list[Row]
    body: bytes


def parse_corp_list_zip(body: bytes) -> list[Row]:
    """CORPCODE.xml entries, all 5 fields verbatim (stock_code incl. ' ' sentinel)."""
    with zipfile.ZipFile(BytesIO(body)) as archive:
        xml_bytes = archive.read("CORPCODE.xml")
    root = ElementTree.fromstring(xml_bytes)
    entries: list[Row] = []
    for element in root.findall("list"):
        entry: Row = {}
        for field in CORP_FIELDS:
            node = element.find(field)
            entry[field] = node.text if node is not None and node.text is not None else ""
        entries.append(entry)
    return entries


def _load_envelope(body: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        raise DartError(f"response is not JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise DartError(f"response is not a JSON object: {type(payload).__name__}")
    return payload


def parse_envelope(
    body: bytes, fields: tuple[str, ...]
) -> tuple[str | None, str | None, list[Row]]:
    """Parse a list-shaped DART envelope (fnlttSinglAcntAll.json).

    Returns (status, message, rows). status 013 (no data) has no ``list`` key
    at all - rows is then empty.
    """
    payload = _load_envelope(body)
    status = payload.get("status")
    message = payload.get("message")
    raw_rows = payload.get("list")
    if raw_rows is None:
        return status, message, []
    if not isinstance(raw_rows, list):
        raise DartError("'list' field is not an array")
    rows = [_text_fields(r, fields) for r in raw_rows if isinstance(r, dict)]
    return status, message, rows


def parse_flat_envelope(body: bytes, fields: tuple[str, ...]) -> tuple[str | None, str | None, Row]:
    """Parse a flat DART envelope (company.json): fields sit at the top level
    alongside status/message, not inside a ``list`` array.

    Returns (status, message, row); row is empty on a non-000 status.
    """
    payload = _load_envelope(body)
    status = payload.get("status")
    message = payload.get("message")
    if status != "000":
        return status, message, {}
    return status, message, _text_fields(payload, fields)


class DartClient:
    """Sequential DART OpenAPI client (no concurrency by design)."""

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
        self._api_key = api_key
        self._max_attempts = max_attempts
        self._client = httpx.Client(
            base_url=BASE_URL,
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> DartClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def fetch_corp_list(self) -> CorpListResponse:
        """corpCode.xml: the full corporation roster (~118k entries)."""
        body, status = self._get_with_retry("corpCode.xml", {})
        return CorpListResponse(
            fetched_at=_utcnow(),
            http_status=status,
            entries=parse_corp_list_zip(body),
            body=body,
        )

    def fetch_company(self, corp_code: str) -> DartEnvelope:
        """company.json: one corporation's profile (flat envelope, not list-shaped)."""
        params = {"corp_code": corp_code}
        body, http_status = self._get_with_retry("company.json", params)
        fetched_at = _utcnow()
        status, message, row = parse_flat_envelope(body, COMPANY_FIELDS)
        if status == "020":
            raise DartQuotaExhausted(f"company.json {params}: daily quota exhausted (020)")
        return DartEnvelope(
            endpoint="company.json",
            params=params,
            fetched_at=fetched_at,
            http_status=http_status,
            api_status=status,
            api_message=message,
            rows=[row] if row else [],
            body=body,
        )

    def fetch_financials(
        self, corp_code: str, bsns_year: str, reprt_code: ReportCode, fs_div: FsDiv
    ) -> DartEnvelope:
        """fnlttSinglAcntAll.json: one report's full account-value list."""
        params = {
            "corp_code": corp_code,
            "bsns_year": bsns_year,
            "reprt_code": reprt_code,
            "fs_div": fs_div,
        }
        return self._fetch_json("fnlttSinglAcntAll.json", params, FINANCIAL_FIELDS)

    def _fetch_json(
        self, endpoint: str, params: dict[str, str], fields: tuple[str, ...]
    ) -> DartEnvelope:
        body, http_status = self._get_with_retry(endpoint, params)
        fetched_at = _utcnow()
        status, message, rows = parse_envelope(body, fields)
        if status == "020":
            raise DartQuotaExhausted(f"{endpoint} {params}: daily quota exhausted (020)")
        return DartEnvelope(
            endpoint=endpoint,
            params=params,
            fetched_at=fetched_at,
            http_status=http_status,
            api_status=status,
            api_message=message,
            rows=rows,
            body=body,
        )

    def _get_with_retry(self, endpoint: str, params: dict[str, str]) -> tuple[bytes, int]:
        request_params = {**params, "crtfc_key": self._api_key}
        last_error: Exception | None = None
        for _attempt in range(self._max_attempts):
            try:
                response = self._client.get(endpoint, params=request_params)
            except httpx.TransportError as exc:
                last_error = exc
                continue
            if response.status_code >= 500:
                last_error = DartError(f"HTTP {response.status_code}")
                continue
            if response.status_code != 200:
                raise DartError(
                    f"{endpoint} {params}: HTTP {response.status_code}: {response.text[:200]}"
                )
            return response.content, response.status_code
        raise DartError(
            f"{endpoint} {params} failed after {self._max_attempts} attempts: {last_error}"
        ) from last_error
