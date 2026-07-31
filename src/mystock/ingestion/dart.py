"""DART OpenAPI client, call budget, raw-file store, corplist/company ingestion.

Implements plan todo 4:

- ``DartClient``: httpx.Client wrapper for https://opendart.fss.or.kr/api. The
  API key (``crtfc_key``) is injected per request from the constructor argument
  and is never logged or persisted; ``request_json`` rows exclude it by
  construction (fingerprints/params are built before the key is attached).
- Vendor envelope parsing: DART answers HTTP 200 with a JSON status envelope.
  000 ok, 013 no_data, 020 quota exceeded -> ``QuotaExhausted`` (abort), the
  known error statuses (010/011/014/021/100/800/900/901) ->
  ``VendorStatusError``, any missing/unrecognized status or unparseable body
  -> ``UnknownVendorStatus``.
- Retries: only transport errors and HTTP 5xx, exponential backoff, at most
  ``max_retries`` total attempts. 013/020 are never retried - they are final
  vendor answers, not transient failures.
- ``CallBudget``: persistent daily budget in ``meta_api_quota_day`` keyed by KST
  date; ``reserve`` raises ``QuotaExhausted`` BEFORE any network call.
- ``RawFileStore``: preserves exact response bytes on disk (identity codec for
  the corpCode zip, gzip for JSON responses) with ``payload_sha256`` over the
  PRE-gzip original bytes. The file is fully written (tmp + os.replace) BEFORE
  the l1a_raw_file row is committed. Rows are written only for envelope-valid
  responses (000/013), so the cache can never serve an error page.
- ``ingest_corplist`` / ``ingest_company_profiles``: sequential (no parallel
  HTTP), resumable via the request_fingerprint cache - a cached raw is
  re-normalized from stored bytes without a network call or budget spend.

Implements plan todo 6 (UPDATE-command only - bootstrap must NOT use list.json):

- ``discover_filings``: list.json incremental filing discovery. Without a
  ``corp_code`` the API caps the date range at 3 months, so the range is
  iterated in 3-month windows, each paginated with page_count=100 until an
  empty/last page. ``last_reprt_at`` is supported (default Y). list.json is
  NEVER served from the raw cache - discovery must always see fresh data.
- Filing registration is append-only: new rcept_no are inserted into
  ``filing`` (receipt_no UNIQUE), already-known ones are skipped. Only
  periodic reports (사업/반기/분기보고서) are registered: report_code and
  business_year are derived deterministically from the report name suffix
  (e.g. "분기보고서 (2026.03)" -> 11013/2026); other disclosure types are
  skipped because the only downstream consumer is fnlttSinglAcntAll, which
  is keyed by (corp, year, reprt_code).
- Amendment heuristic (the API gives NO parent receipt field): the prefixes
  [기재정정]/[첨부정정]/[첨부추가]/[정정명령부과] are stripped to a canonical
  report name; a prefixed filing is linked via ``amends_receipt_no`` to the
  same-corp, same-canonical-name filing with the nearest EARLIER rcept_dt.
  No candidate -> NULL (never guess). ``is_amendment``=1 iff a prefix was
  present. Raw report_nm is stored verbatim; normalization happens on the fly.
- Cache bypass: each list.json raw is stored with revision_token = the
  highest rcept_no in the page, and ``latest_filing_revision_token`` gives
  downstream financial ingestion the current token per (corp, year, reprt);
  a newly discovered amendment changes the token so stale cached raws miss.

Response payloads are data only: bytes are stored verbatim, JSON is parsed
with json.loads, XML with xml.etree.ElementTree. No field is ever eval'd,
exec'd, or otherwise executed.
"""

import calendar
import gzip
import hashlib
import io
import json
import os
import re
import sqlite3
import time
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import httpx

from mystock.config import Settings
from mystock.domain.identifiers import RawFileId
from mystock.storage.database import resolve_stored_path, stored_path_text

BASE_URL = "https://opendart.fss.or.kr/api/"
CORPCODE_ENDPOINT = "corpCode.xml"
COMPANY_ENDPOINT = "company.json"
LIST_ENDPOINT = "list.json"

# list.json constraints (research: opendart-api.md): with corp_code omitted the
# date range is capped at 3 months; page_count max is 100 rows per page.
LIST_WINDOW_MONTHS = 3
LIST_PAGE_COUNT = 100

# Amendment prefixes on report_nm. The API provides no parent receipt number,
# so amendments are recognized and canonicalized via these prefixes only.
AMENDMENT_PREFIXES = ("기재정정", "첨부정정", "첨부추가", "정정명령부과")
_AMENDMENT_PREFIX_RE = re.compile(r"^\[(" + "|".join(AMENDMENT_PREFIXES) + r")\]\s*")
_PERIODIC_REPORT_RE = re.compile(r"^(사업보고서|반기보고서|분기보고서)\((\d{4})\.(\d{2})\)")
_QUARTER_REPORT_CODES = {"03": "11013", "09": "11014"}  # 1Q / 3Q by fiscal month

# Hung-connection guard: explicit connect/read/write/pool timeouts.
DEFAULT_TIMEOUT = httpx.Timeout(connect=10.0, read=30.0, write=10.0, pool=10.0)
DEFAULT_MAX_RETRIES = 3
DEFAULT_BACKOFF_BASE_SECONDS = 0.5

KST = ZoneInfo("Asia/Seoul")
DART_DAILY_HARD_LIMIT = 20_000  # vendor limit; Settings.daily_api_budget keeps headroom

VENDOR_STATUS_OK = "000"
VENDOR_STATUS_NO_DATA = "013"
VENDOR_STATUS_QUOTA_EXCEEDED = "020"

# Known vendor error statuses (research: opendart-api.md). Anything not listed
# here and not 000/013/020 is an UnknownVendorStatus.
ERROR_VENDOR_STATUSES: dict[str, str] = {
    "010": "unregistered API key",
    "011": "suspended API key",
    "014": "requested file does not exist",
    "021": "more than 100 corporations in one request",
    "100": "invalid request field value",
    "800": "system maintenance",
    "900": "undefined vendor error",
    "901": "personal data retention expired",
}

# Key problems are config-fatal: continuing a multi-thousand-call loop would
# just burn budget on guaranteed failures.
FATAL_VENDOR_STATUSES = frozenset({"010", "011"})

NORMALIZER_CORPLIST = "corplist.v1"
NORMALIZER_COMPANY = "company.v1"
NORMALIZER_LIST = "list.v1"

StorageCodec = Literal["identity", "gzip"]


class DartError(Exception):
    """Base class for all DART ingestion failures."""


class QuotaExhausted(DartError):
    """Daily budget spent (local reserve) or vendor status 020. Abort the run."""


class VendorStatusError(DartError):
    """A known vendor error status (010/011/014/021/100/800/900/901)."""

    def __init__(self, status: str, message: str | None) -> None:
        self.status = status
        self.message = message
        description = ERROR_VENDOR_STATUSES.get(status, "vendor error")
        super().__init__(f"DART status {status} ({description}): {message or 'no message'}")


class UnknownVendorStatus(DartError):
    """Missing/unrecognized vendor status, or a body that is not a valid envelope."""

    def __init__(self, status: str | None, message: str | None) -> None:
        self.status = status
        self.message = message
        super().__init__(f"unknown DART status {status!r}: {message or 'no message'}")


class DartTransportError(DartError):
    """Transport-level failure (DNS/connect/read) after all retries."""


class DartHttpError(DartError):
    """Non-retryable HTTP status, or 5xx persisting after all retries."""

    def __init__(self, http_status: int, detail: str) -> None:
        self.http_status = http_status
        super().__init__(f"HTTP {http_status}: {detail}")


class CorplistParseError(DartError):
    """corpCode zip/CORPCODE.xml could not be parsed; raw bytes are preserved."""


class CompanyParseError(DartError):
    """company.json body with status 000 could not be parsed; raw is preserved."""


class FilingListParseError(DartError):
    """list.json body with status 000 could not be parsed; raw is preserved."""


class RawFileIntegrityError(DartError):
    """Stored raw bytes no longer match the recorded payload_sha256."""


def _utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _kst_today() -> date:
    return datetime.now(KST).date()


def request_fingerprint(params: Mapping[str, str]) -> str:
    """Stable fingerprint of the SANITIZED request params (never includes crtfc_key)."""
    canonical = json.dumps(dict(params), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class FetchedPayload:
    """One HTTP response body plus provenance. ``params`` is sanitized (no key)."""

    endpoint: str
    params: dict[str, str]
    body: bytes
    http_status: int
    vendor_status: str | None
    vendor_message: str | None
    requested_at: str
    received_at: str

    @property
    def fingerprint(self) -> str:
        return request_fingerprint(self.params)


class DartClient:
    """Sequential httpx-based client for the OpenDART API.

    Retry policy: transport errors and HTTP 5xx only, exponential backoff
    (backoff_base * 2**attempt), at most max_retries total attempts. Vendor
    statuses are final answers and are never retried. ``sleep`` is injectable
    so tests stay deterministic (no real waiting).
    """

    def __init__(
        self,
        api_key: str,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: httpx.Timeout | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_base: float = DEFAULT_BACKOFF_BASE_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("DART API key must be a non-empty string")
        self._api_key = api_key
        self.timeout = timeout or DEFAULT_TIMEOUT
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self._sleep = sleep
        self._client = httpx.Client(
            base_url=BASE_URL, transport=transport, timeout=self.timeout
        )

    @classmethod
    def from_settings(cls, settings: Settings, **kwargs: Any) -> "DartClient":
        """Build a client, pulling the key out of the SecretStr exactly once."""
        return cls(settings.dart_api_key.get_secret_value(), **kwargs)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "DartClient":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def fetch_json(self, endpoint: str, params: Mapping[str, str] | None = None) -> FetchedPayload:
        """GET a JSON endpoint. Returns 000/013 payloads; raises on everything else."""
        sanitized = dict(params or {})
        response, requested_at, received_at = self._send(endpoint, sanitized)
        vendor_status, vendor_message = self._classify_envelope(response.content)
        return FetchedPayload(
            endpoint=endpoint,
            params=sanitized,
            body=response.content,
            http_status=response.status_code,
            vendor_status=vendor_status,
            vendor_message=vendor_message,
            requested_at=requested_at,
            received_at=received_at,
        )

    def fetch_binary(
        self, endpoint: str, params: Mapping[str, str] | None = None
    ) -> FetchedPayload:
        """GET a binary (zip) endpoint. Error envelopes (JSON) are detected and raised."""
        sanitized = dict(params or {})
        response, requested_at, received_at = self._send(endpoint, sanitized)
        if response.content.lstrip()[:1] == b"{":
            vendor_status, vendor_message = self._classify_envelope(response.content)
            raise UnknownVendorStatus(
                vendor_status,
                f"expected a binary payload from {endpoint} but got a JSON envelope "
                f"(status {vendor_status}: {vendor_message})",
            )
        return FetchedPayload(
            endpoint=endpoint,
            params=sanitized,
            body=response.content,
            http_status=response.status_code,
            vendor_status=None,
            vendor_message=None,
            requested_at=requested_at,
            received_at=received_at,
        )

    def _send(
        self, endpoint: str, sanitized_params: dict[str, str]
    ) -> tuple[httpx.Response, str, str]:
        """One logical request with retries; key attached here and nowhere else."""
        wire_params = {**sanitized_params, "crtfc_key": self._api_key}
        requested_at = _utcnow()
        for attempt in range(self.max_retries):
            try:
                response = self._client.get(endpoint, params=wire_params)
            except httpx.TransportError as exc:
                if attempt < self.max_retries - 1:
                    self._sleep(self.backoff_base * (2**attempt))
                    continue
                raise DartTransportError(
                    f"transport error after {self.max_retries} attempts: {exc}"
                ) from exc
            if response.status_code >= 500:
                if attempt < self.max_retries - 1:
                    self._sleep(self.backoff_base * (2**attempt))
                    continue
                raise DartHttpError(
                    response.status_code,
                    f"server error persisted after {self.max_retries} attempts",
                )
            received_at = _utcnow()
            if response.status_code != 200:
                raise DartHttpError(response.status_code, "unexpected HTTP status (no retry)")
            return response, requested_at, received_at
        raise DartTransportError("unreachable: retry loop exited without a result")

    @staticmethod
    def _classify_envelope(body: bytes) -> tuple[str, str | None]:
        """Return (status, message) for 000/013; raise for all other envelopes."""
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise UnknownVendorStatus(None, f"unparseable response envelope: {exc}") from exc
        if not isinstance(data, dict):
            raise UnknownVendorStatus(None, "response envelope is not a JSON object")
        status = data.get("status")
        message = data.get("message")
        if not isinstance(status, str) or not status.strip():
            raise UnknownVendorStatus(
                status if isinstance(status, str) else None,
                message if isinstance(message, str) else "missing status field",
            )
        status = status.strip()
        message = message if isinstance(message, str) else None
        if status == VENDOR_STATUS_QUOTA_EXCEEDED:
            raise QuotaExhausted(f"DART status 020: daily quota exceeded ({message})")
        if status in ERROR_VENDOR_STATUSES:
            raise VendorStatusError(status, message)
        if status not in (VENDOR_STATUS_OK, VENDOR_STATUS_NO_DATA):
            raise UnknownVendorStatus(status, message)
        return status, message


class CallBudget:
    """Persistent daily call budget backed by meta_api_quota_day (KST dates).

    ``reserve`` commits immediately so a crash never under-counts spent calls
    (over-counting on crash is acceptable; under-counting risks the vendor ban).
    ``today`` is injectable for deterministic tests.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        source: str = "dart",
        daily_budget: int = 19_500,
        today: Callable[[], date] | None = None,
    ) -> None:
        if daily_budget <= 0:
            raise ValueError("daily_budget must be positive")
        if daily_budget > DART_DAILY_HARD_LIMIT and source == "dart":
            raise ValueError(f"daily_budget {daily_budget} exceeds DART hard limit 20,000")
        self._conn = conn
        self._source = source
        self._daily_budget = daily_budget
        self._today = today or _kst_today

    def reserve(self, calls: int = 1) -> int:
        """Reserve ``calls`` against today; raise QuotaExhausted BEFORE any network use."""
        if calls < 1:
            raise ValueError("calls must be >= 1")
        quota_date = self._today().isoformat()
        row = self._conn.execute(
            "SELECT reserved_calls, hard_limit FROM meta_api_quota_day"
            " WHERE source = ? AND quota_date = ?",
            (self._source, quota_date),
        ).fetchone()
        if row is None:
            reserved, hard_limit = 0, self._daily_budget
        else:
            reserved, hard_limit = row
        if reserved + calls > hard_limit:
            raise QuotaExhausted(
                f"{self._source} daily budget exhausted for {quota_date}: "
                f"{reserved} reserved + {calls} requested > {hard_limit} limit"
            )
        with self._conn:
            self._conn.execute(
                "INSERT INTO meta_api_quota_day (source, quota_date, reserved_calls, hard_limit)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT(source, quota_date) DO UPDATE SET"
                " reserved_calls = reserved_calls + excluded.reserved_calls",
                (self._source, quota_date, calls, hard_limit),
            )
        return hard_limit - (reserved + calls)

    def remaining(self) -> int:
        """Calls still reservable today (full budget if nothing reserved yet)."""
        row = self._conn.execute(
            "SELECT reserved_calls, hard_limit FROM meta_api_quota_day"
            " WHERE source = ? AND quota_date = ?",
            (self._source, self._today().isoformat()),
        ).fetchone()
        if row is None:
            return self._daily_budget
        return row[1] - row[0]


@dataclass(frozen=True)
class StoredRawFile:
    id: RawFileId
    file_path: Path
    payload_sha256: str
    vendor_status: str | None
    storage_codec: StorageCodec
    request_fingerprint: str


class RawFileStore:
    """Writes response bytes to disk and registers them in l1a_raw_file.

    Atomicity rule: the payload file is fully written (tmp file + os.replace)
    BEFORE the l1a_raw_file row is inserted and committed, so a registered raw is
    never a partial file and a crash leaves at worst an unreferenced file.
    """

    def __init__(self, conn: sqlite3.Connection, data_root: Path | None = None) -> None:
        self._conn = conn
        self._data_root = data_root

    def find(
        self,
        source: str,
        endpoint: str,
        fingerprint: str,
        *,
        revision_token: str | None = None,
    ) -> StoredRawFile | None:
        """Latest registered raw for an identical request (cache lookup).

        When ``revision_token`` is given (e.g. the current rcept_no for a
        corp/year/report slot), only a raw stored with that exact token
        matches - a newly discovered amendment changes the token, so stale
        cached raws are bypassed. None keeps the unconstrained legacy lookup.
        """
        sql = (
            "SELECT id, file_path, payload_sha256, vendor_status, storage_codec,"
            " request_fingerprint FROM l1a_raw_file"
            " WHERE source = ? AND endpoint = ? AND request_fingerprint = ?"
        )
        args: list[str] = [source, endpoint, fingerprint]
        if revision_token is not None:
            sql += " AND revision_token = ?"
            args.append(revision_token)
        sql += " ORDER BY id DESC LIMIT 1"
        row = self._conn.execute(sql, args).fetchone()
        if row is None:
            return None
        return StoredRawFile(
            id=RawFileId(row[0]),
            file_path=Path(row[1]),
            payload_sha256=row[2],
            vendor_status=row[3],
            storage_codec=row[4],
            request_fingerprint=row[5],
        )

    def save(
        self,
        *,
        ingestion_run_id: int,
        source: str,
        endpoint: str,
        params: Mapping[str, str],
        payload: FetchedPayload,
        directory: Path,
        filename: str,
        codec: StorageCodec,
        revision_token: str | None = None,
    ) -> StoredRawFile:
        """Write payload bytes (codec applied), then commit the l1a_raw_file row."""
        body = payload.body
        digest = hashlib.sha256(body).hexdigest()
        on_disk = body if codec == "identity" else gzip.compress(body, compresslevel=9, mtime=0)
        directory.mkdir(parents=True, exist_ok=True)
        final_path = directory / filename
        tmp_path = directory / f".{filename}.tmp"
        tmp_path.write_bytes(on_disk)
        os.replace(tmp_path, final_path)
        fingerprint = request_fingerprint(params)
        request_json = json.dumps(dict(params), ensure_ascii=False, sort_keys=True)
        with self._conn:
            cursor = self._conn.execute(
                "INSERT INTO l1a_raw_file ("
                " ingestion_run_id, source, endpoint, request_fingerprint, revision_token,"
                " request_json, requested_at, received_at, http_status, vendor_status,"
                " vendor_message, storage_codec, file_path, payload_sha256"
                " ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ingestion_run_id,
                    source,
                    endpoint,
                    fingerprint,
                    revision_token,
                    request_json,
                    payload.requested_at,
                    payload.received_at,
                    payload.http_status,
                    payload.vendor_status,
                    payload.vendor_message,
                    codec,
                    stored_path_text(final_path, self._data_root),
                    digest,
                ),
            )
        return StoredRawFile(
            id=RawFileId(cursor.lastrowid or 0),
            file_path=final_path,
            payload_sha256=digest,
            vendor_status=payload.vendor_status,
            storage_codec=codec,
            request_fingerprint=fingerprint,
        )

    def load_bytes(self, stored: StoredRawFile) -> bytes:
        """Read back the original (pre-gzip) bytes; verify the recorded sha256."""
        on_disk = resolve_stored_path(stored.file_path, self._data_root).read_bytes()
        body = gzip.decompress(on_disk) if stored.storage_codec == "gzip" else on_disk
        actual = hashlib.sha256(body).hexdigest()
        if actual != stored.payload_sha256:
            raise RawFileIntegrityError(
                f"{stored.file_path}: sha256 {actual} != recorded {stored.payload_sha256}"
            )
        return body


@dataclass(frozen=True)
class CorplistEntry:
    corp_code: str
    corp_name: str
    stock_code: str | None  # None for non-listed reporters (blank in CORPCODE.xml)


@dataclass(frozen=True)
class CompanyProfileData:
    corp_class: str | None  # corp_cls: Y=KOSPI, K=KOSDAQ, N=KONEX, E=other
    industry_code: str | None  # induty_code (KSIC); 64-66 = financial sector
    fiscal_month: int | None  # acc_mt (결산월)


@dataclass(frozen=True)
class CorplistIngestResult:
    raw_file_id: RawFileId
    corporations_upserted: int
    securities_upserted: int
    skipped_malformed: int
    from_cache: bool


@dataclass(frozen=True)
class CompanyIngestResult:
    targets: int
    profiles_upserted: int
    no_data: int
    errors: int
    cached: int
    fetched: int
    quota_exhausted: bool


def _begin_run(conn: sqlite3.Connection, source: str, kind: str) -> int:
    with conn:
        cursor = conn.execute(
            "INSERT INTO l1a_ingestion_run (source, kind, started_at) VALUES (?, ?, ?)",
            (source, kind, _utcnow()),
        )
    return cursor.lastrowid or 0


def _finish_run(
    conn: sqlite3.Connection, run_id: int, outcome: str, detail: Mapping[str, object] | None
) -> None:
    detail_json = (
        json.dumps(dict(detail), ensure_ascii=False, sort_keys=True) if detail is not None else None
    )
    with conn:
        conn.execute(
            "UPDATE l1a_ingestion_run SET finished_at = ?, outcome = ?, detail_json = ?"
            " WHERE id = ?",
            (_utcnow(), outcome, detail_json, run_id),
        )


def _record_normalization(
    conn: sqlite3.Connection,
    raw_file_id: RawFileId,
    normalizer: str,
    outcome: str,
    detail: Mapping[str, object] | None = None,
) -> None:
    """Append a l1a_normalization_run; idempotent per (raw_file_id, normalizer_version)."""
    detail_json = (
        json.dumps(dict(detail), ensure_ascii=False, sort_keys=True) if detail is not None else None
    )
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO l1a_normalization_run ("
            " raw_file_id, normalizer_version, outcome, detail_json, started_at, finished_at"
            " ) VALUES (?, ?, ?, ?, ?, ?)",
            (int(raw_file_id), normalizer, outcome, detail_json, _utcnow(), _utcnow()),
        )


def parse_corplist_zip(body: bytes) -> tuple[list[CorplistEntry], int]:
    """Unzip the corpCode payload and parse CORPCODE.xml.

    Returns (entries, skipped_malformed). Raises CorplistParseError on a
    corrupt zip, missing member, malformed XML, or zero usable entries; the
    caller has already preserved the raw bytes at that point.
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(body))
    except zipfile.BadZipFile as exc:
        raise CorplistParseError(f"corpCode payload is not a valid zip: {exc}") from exc
    with archive:
        members = [name for name in archive.namelist() if name.upper().endswith("CORPCODE.XML")]
        if not members:
            raise CorplistParseError("CORPCODE.xml not found inside the corpCode zip")
        xml_bytes = archive.read(members[0])
    try:
        root = ElementTree.fromstring(xml_bytes)
    except ElementTree.ParseError as exc:
        raise CorplistParseError(f"CORPCODE.xml is not well-formed XML: {exc}") from exc
    entries: list[CorplistEntry] = []
    skipped = 0
    for node in root.iter("list"):
        corp_code = (node.findtext("corp_code") or "").strip()
        corp_name = (node.findtext("corp_name") or "").strip()
        stock_code = (node.findtext("stock_code") or "").strip()
        if len(corp_code) != 8 or not corp_name:
            skipped += 1  # counted and reported, never silently dropped
            continue
        entries.append(
            CorplistEntry(corp_code=corp_code, corp_name=corp_name, stock_code=stock_code or None)
        )
    if not entries:
        raise CorplistParseError("CORPCODE.xml contained no usable <list> entries")
    return entries, skipped


def parse_company_profile(body: bytes) -> CompanyProfileData:
    """Extract profile fields from a company.json body (status already validated)."""
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CompanyParseError(f"company.json body is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise CompanyParseError("company.json body is not a JSON object")
    corp_class = (data.get("corp_cls") or "").strip() or None
    industry_code = (data.get("induty_code") or "").strip() or None
    acc_mt = (data.get("acc_mt") or "").strip()
    fiscal_month: int | None = None
    if acc_mt:
        try:
            month = int(acc_mt)
        except ValueError:
            month = 0
        if 1 <= month <= 12:
            fiscal_month = month
    return CompanyProfileData(
        corp_class=corp_class, industry_code=industry_code, fiscal_month=fiscal_month
    )


def ingest_corplist(
    conn: sqlite3.Connection,
    client: DartClient,
    store: RawFileStore,
    settings: Settings,
    *,
    force: bool = False,
    today: date | None = None,
) -> CorplistIngestResult:
    """Download corpCode.xml, preserve raw bytes, upsert corporation/security.

    A cached raw for the identical request (same fingerprint) is re-normalized
    from stored bytes without a network call or budget spend; pass force=True
    to refresh. On a corrupt zip the raw file stays on disk and the failure is
    recorded (l1a_normalization_run outcome='error', run outcome='failed').
    """
    run_id = _begin_run(conn, "dart", "corplist")
    budget = CallBudget(
        conn,
        source="dart",
        daily_budget=settings.daily_api_budget,
        today=(lambda: today) if today is not None else None,
    )
    params: dict[str, str] = {}
    fingerprint = request_fingerprint(params)
    from_cache = False
    try:
        cached = None if force else store.find("dart", CORPCODE_ENDPOINT, fingerprint)
        if cached is not None:
            stored = cached
            from_cache = True
        else:
            budget.reserve(1)  # raises BEFORE any network call
            payload = client.fetch_binary(CORPCODE_ENDPOINT, params)
            day = (today or _kst_today()).strftime("%Y%m%d")
            stored = store.save(
                ingestion_run_id=run_id,
                source="dart",
                endpoint=CORPCODE_ENDPOINT,
                params=params,
                payload=payload,
                directory=settings.l1_dart_corplist_dir,
                filename=f"corpCode_{day}.zip",
                codec="identity",
            )
    except QuotaExhausted as exc:
        _finish_run(conn, run_id, "quota_exhausted", {"error": str(exc)})
        raise
    try:
        body = store.load_bytes(stored)
        entries, skipped = parse_corplist_zip(body)
    except (CorplistParseError, RawFileIntegrityError) as exc:
        _record_normalization(conn, stored.id, NORMALIZER_CORPLIST, "error", {"error": str(exc)})
        _finish_run(conn, run_id, "failed", {"error": str(exc)})
        raise

    now = _utcnow()
    with conn:
        for entry in entries:
            conn.execute(
                "INSERT INTO l1b_corporation (corp_code, corp_name, created_at) VALUES (?, ?, ?)"
                " ON CONFLICT(corp_code) DO UPDATE SET corp_name = excluded.corp_name",
                (entry.corp_code, entry.corp_name, now),
            )
            corporation_id = conn.execute(
                "SELECT id FROM l1b_corporation WHERE corp_code = ?", (entry.corp_code,)
            ).fetchone()[0]
            if entry.stock_code is None:
                continue  # non-listed reporter: corporation only, no security row
            conn.execute(
                "INSERT INTO l1b_security (corporation_id, stock_code, security_name, created_at)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT(stock_code) DO UPDATE SET"
                " corporation_id = excluded.corporation_id,"
                " security_name = excluded.security_name",
                (corporation_id, entry.stock_code, entry.corp_name, now),
            )
    securities = sum(1 for entry in entries if entry.stock_code is not None)
    detail: dict[str, object] = {
        "corporations": len(entries),
        "securities": securities,
        "skipped_malformed": skipped,
        "from_cache": from_cache,
    }
    _record_normalization(conn, stored.id, NORMALIZER_CORPLIST, "data", detail)
    _finish_run(conn, run_id, "complete", detail)
    return CorplistIngestResult(
        raw_file_id=stored.id,
        corporations_upserted=len(entries),
        securities_upserted=securities,
        skipped_malformed=skipped,
        from_cache=from_cache,
    )


def ingest_company_profiles(
    conn: sqlite3.Connection,
    client: DartClient,
    store: RawFileStore,
    settings: Settings,
    *,
    corp_codes: list[str] | None = None,
    force: bool = False,
    today: date | None = None,
) -> CompanyIngestResult:
    """Fetch company.json for every corporation that has a stock_code.

    One call per corporation (~2,600 for the full listed universe), sequential,
    each guarded by the daily budget. Cached raws (same request fingerprint)
    are re-normalized from stored bytes with no network call; force=True
    refreshes. 013 is recorded as no_data (and cached as such). QuotaExhausted
    stops the loop cleanly with partial progress preserved.
    """
    run_id = _begin_run(conn, "dart", "company")
    budget = CallBudget(
        conn,
        source="dart",
        daily_budget=settings.daily_api_budget,
        today=(lambda: today) if today is not None else None,
    )
    targets = _corporations_with_stock(conn, corp_codes)
    fetched = cached = profiles = no_data = errors = 0
    quota_exhausted = False
    outcome = "complete"
    for corporation_id, corp_code in targets:
        params = {"corp_code": corp_code}
        fingerprint = request_fingerprint(params)
        try:
            stored = None if force else store.find("dart", COMPANY_ENDPOINT, fingerprint)
            if stored is not None:
                cached += 1
            else:
                budget.reserve(1)  # raises BEFORE any network call
                payload = client.fetch_json(COMPANY_ENDPOINT, params)
                stored = store.save(
                    ingestion_run_id=run_id,
                    source="dart",
                    endpoint=COMPANY_ENDPOINT,
                    params=params,
                    payload=payload,
                    directory=settings.l1_dart_company_dir,
                    filename=f"{corp_code}.json.gz",
                    codec="gzip",
                )
                fetched += 1
        except QuotaExhausted:
            quota_exhausted = True
            outcome = "quota_exhausted"
            break
        except VendorStatusError as exc:
            errors += 1
            if exc.status in FATAL_VENDOR_STATUSES:
                _finish_run(conn, run_id, "failed", {"error": str(exc), "corp_code": corp_code})
                raise
            continue
        except DartError:
            errors += 1  # transport/http/envelope/integrity failure: skip this corp
            continue

        if stored.vendor_status == VENDOR_STATUS_NO_DATA:
            _record_normalization(
                conn, stored.id, NORMALIZER_COMPANY, "no_data", {"corp_code": corp_code}
            )
            no_data += 1
            continue
        try:
            profile = parse_company_profile(store.load_bytes(stored))
        except (CompanyParseError, RawFileIntegrityError) as exc:
            _record_normalization(
                conn, stored.id, NORMALIZER_COMPANY, "error", {"error": str(exc)}
            )
            errors += 1
            continue
        with conn:
            conn.execute(
                "INSERT INTO l1b_corporation_profile ("
                " corporation_id, corp_class, industry_code, fiscal_month, updated_at"
                " ) VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(corporation_id) DO UPDATE SET"
                " corp_class = excluded.corp_class,"
                " industry_code = excluded.industry_code,"
                " fiscal_month = excluded.fiscal_month,"
                " updated_at = excluded.updated_at",
                (
                    corporation_id,
                    profile.corp_class,
                    profile.industry_code,
                    profile.fiscal_month,
                    _utcnow(),
                ),
            )
        _record_normalization(conn, stored.id, NORMALIZER_COMPANY, "data", {"corp_code": corp_code})
        profiles += 1

    detail: dict[str, object] = {
        "targets": len(targets),
        "fetched": fetched,
        "cached": cached,
        "profiles": profiles,
        "no_data": no_data,
        "errors": errors,
    }
    _finish_run(conn, run_id, outcome, detail)
    return CompanyIngestResult(
        targets=len(targets),
        profiles_upserted=profiles,
        no_data=no_data,
        errors=errors,
        cached=cached,
        fetched=fetched,
        quota_exhausted=quota_exhausted,
    )


def _corporations_with_stock(
    conn: sqlite3.Connection, corp_codes: list[str] | None
) -> list[tuple[int, str]]:
    sql = (
        "SELECT DISTINCT c.id, c.corp_code FROM l1b_corporation c"
        " JOIN l1b_security s ON s.corporation_id = c.id"
    )
    args: list[str] = []
    if corp_codes:
        sql += f" WHERE c.corp_code IN ({', '.join('?' for _ in corp_codes)})"
        args.extend(corp_codes)
    sql += " ORDER BY c.corp_code"
    return [(row[0], row[1]) for row in conn.execute(sql, args)]


# ------------------------------------------------------- filing discovery (todo 6)
#
# list.json is the UPDATE command's incremental discovery source ONLY. The
# bootstrap orchestrator (todo 7) must never call it - bootstrap iterates
# (corp, year, reprt) directly against fnlttSinglAcntAll.


@dataclass(frozen=True)
class FilingListEntry:
    """One usable row of a list.json page (required fields already validated)."""

    corp_code: str
    report_nm: str  # verbatim, prefixes included
    rcept_no: str
    rcept_dt: str  # YYYYMMDD
    corp_cls: str | None
    stock_code: str | None


@dataclass(frozen=True)
class NewFiling:
    """A filing registered by the discovery run (was not in the table before)."""

    receipt_no: str
    corp_code: str
    report_code: str  # 11011 | 11012 | 11013 | 11014
    business_year: str
    accepted_at: str  # rcept_dt
    is_amendment: bool
    amends_receipt_no: str | None

    @property
    def revision_token(self) -> str:
        """Cache-bypass token for downstream financial ingestion (== receipt_no)."""
        return self.receipt_no


@dataclass(frozen=True)
class FilingDiscoveryResult:
    pages_fetched: int
    rows_seen: int
    new_filings: tuple[NewFiling, ...]
    already_known: int
    duplicates_in_payload: int
    skipped_malformed: int
    skipped_non_periodic: int
    skipped_unknown_corp: int
    quota_exhausted: bool


def normalize_report_name(report_nm: str) -> tuple[str, bool]:
    """Strip amendment prefixes; return (canonical key, had_prefix).

    The canonical key has ALL whitespace removed so "사업보고서 (2024.12)" and
    "[기재정정]사업보고서(2024.12)" canonicalize identically. Multiple stacked
    prefixes are stripped repeatedly.
    """
    name = report_nm.strip()
    had_prefix = False
    while True:
        match = _AMENDMENT_PREFIX_RE.match(name)
        if match is None:
            break
        had_prefix = True
        name = name[match.end() :].strip()
    return "".join(name.split()), had_prefix


def classify_periodic_report(canonical_name: str) -> tuple[str, str] | None:
    """Map a canonical report name to (report_code, business_year), or None.

    Periodic reports carry a "(YYYY.MM)" suffix: 사업보고서 -> 11011,
    반기보고서 -> 11012, 분기보고서 -> 11013 (month 03) or 11014 (month 09).
    Anything else (other disclosure types, unparseable suffix, unexpected
    quarter month) is not registrable and returns None.
    """
    match = _PERIODIC_REPORT_RE.match(canonical_name)
    if match is None:
        return None
    kind, year, month = match.group(1), match.group(2), match.group(3)
    if kind == "사업보고서":
        return "11011", year
    if kind == "반기보고서":
        return "11012", year
    report_code = _QUARTER_REPORT_CODES.get(month)
    return (report_code, year) if report_code is not None else None


def parse_filing_list(body: bytes) -> tuple[list[FilingListEntry], int, int | None]:
    """Parse a list.json body (envelope status already validated as 000).

    Returns (entries, skipped_malformed, total_page). Rows missing any of
    rcept_no/corp_code/report_nm/rcept_dt are counted as malformed, never
    silently dropped. Raises FilingListParseError on an unparseable body or a
    non-list ``list`` field; the caller has preserved the raw bytes.
    """
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FilingListParseError(f"list.json body is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise FilingListParseError("list.json body is not a JSON object")
    total_page: int | None = None
    raw_total_page = data.get("total_page")
    if isinstance(raw_total_page, int):
        total_page = raw_total_page
    elif isinstance(raw_total_page, str) and raw_total_page.strip().isdigit():
        total_page = int(raw_total_page.strip())
    rows = data.get("list")
    entries: list[FilingListEntry] = []
    skipped = 0
    if rows is None:
        return entries, skipped, total_page
    if not isinstance(rows, list):
        raise FilingListParseError("list.json 'list' field is not an array")
    for row in rows:
        if not isinstance(row, dict):
            skipped += 1
            continue
        rcept_no = str(row.get("rcept_no") or "").strip()
        corp_code = str(row.get("corp_code") or "").strip()
        report_nm = str(row.get("report_nm") or "").strip()
        rcept_dt = str(row.get("rcept_dt") or "").strip()
        if not (rcept_no and corp_code and report_nm and rcept_dt):
            skipped += 1
            continue
        corp_cls = str(row.get("corp_cls") or "").strip() or None
        stock_code = str(row.get("stock_code") or "").strip() or None
        entries.append(
            FilingListEntry(
                corp_code=corp_code,
                report_nm=report_nm,
                rcept_no=rcept_no,
                rcept_dt=rcept_dt,
                corp_cls=corp_cls,
                stock_code=stock_code,
            )
        )
    return entries, skipped, total_page


def _add_months(day: date, months: int) -> date:
    month_index = day.month - 1 + months
    year = day.year + month_index // 12
    month = month_index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def iter_list_windows(start: date, end: date) -> list[tuple[date, date]]:
    """Split [start, end] into contiguous windows satisfying the 3-month cap."""
    windows: list[tuple[date, date]] = []
    current = start
    while current <= end:
        window_end = _add_months(current, LIST_WINDOW_MONTHS) - timedelta(days=1)
        windows.append((current, min(window_end, end)))
        current = window_end + timedelta(days=1)
    return windows


def _find_amendment_target(
    conn: sqlite3.Connection, corporation_id: int, canonical_name: str, rcept_dt: str
) -> str | None:
    """Receipt no of the nearest EARLIER same-corp, same-canonical-name filing.

    Candidates include earlier amendments (chains link step by step). Strictly
    earlier rcept_dt only - a same-day candidate is ambiguous and never
    guessed. Returns None when there is no candidate.
    """
    rows = conn.execute(
        "SELECT receipt_no, report_name, accepted_at FROM l1b_filing WHERE corporation_id = ?",
        (corporation_id,),
    ).fetchall()
    best: tuple[str, str] | None = None  # (receipt_no, accepted_at)
    for receipt_no, report_name, accepted_at in rows:
        if report_name is None or accepted_at is None or accepted_at >= rcept_dt:
            continue
        candidate_key, _ = normalize_report_name(report_name)
        if candidate_key != canonical_name:
            continue
        if best is None or (accepted_at, receipt_no) > (best[1], best[0]):
            best = (receipt_no, accepted_at)
    return best[0] if best is not None else None


def latest_filing_revision_token(
    conn: sqlite3.Connection, corp_code: str, business_year: str, report_code: str
) -> str | None:
    """Newest receipt_no registered for a (corp, year, reprt) slot.

    Downstream financial ingestion passes this as the revision_token of both
    its cache lookup and its l1a_raw_file rows: a newly discovered amendment
    changes the token, so a cached raw stored under the old receipt no longer
    matches and is bypassed (append-only; originals are never overwritten).
    """
    row = conn.execute(
        "SELECT f.receipt_no FROM l1b_filing f"
        " JOIN l1b_corporation c ON c.id = f.corporation_id"
        " WHERE c.corp_code = ? AND f.business_year = ? AND f.report_code = ?"
        " ORDER BY f.accepted_at DESC, f.receipt_no DESC LIMIT 1",
        (corp_code, business_year, report_code),
    ).fetchone()
    return row[0] if row is not None else None


def discover_filings(
    conn: sqlite3.Connection,
    client: DartClient,
    store: RawFileStore,
    settings: Settings,
    *,
    start_date: date,
    end_date: date | None = None,
    corp_code: str | None = None,
    last_reprt_at: bool = True,
    today: date | None = None,
) -> FilingDiscoveryResult:
    """Discover new/amended filings via list.json and register them (append-only).

    UPDATE-command only. With ``corp_code`` omitted the range is iterated in
    3-month windows (API cap); each window is paginated at page_count=100
    until an empty page or the last page. list.json responses are always
    fetched fresh (never cache-served) and preserved under
    filings/list_<params_hash>.json.gz with revision_token = the page's
    highest rcept_no. Filings are registered per window in chronological
    order so amendment chains link correctly within and across windows.
    QuotaExhausted stops the run cleanly with partial progress preserved.
    """
    final_end = end_date or today or _kst_today()
    if start_date > final_end:
        raise ValueError(f"start_date {start_date} is after end_date {final_end}")
    run_id = _begin_run(conn, "dart", "filings")
    budget = CallBudget(
        conn,
        source="dart",
        daily_budget=settings.daily_api_budget,
        today=(lambda: today) if today is not None else None,
    )
    windows = (
        [(start_date, final_end)]
        if corp_code is not None
        else iter_list_windows(start_date, final_end)
    )
    pages_fetched = rows_seen = already_known = 0
    duplicates = malformed = non_periodic = unknown_corp = 0
    new_filings: list[NewFiling] = []
    quota_exhausted = False

    for window_start, window_end in windows:
        if quota_exhausted:
            break
        window_entries: list[FilingListEntry] = []
        page_no = 1
        total_page: int | None = None
        while True:
            params = {
                "bgn_de": window_start.strftime("%Y%m%d"),
                "end_de": window_end.strftime("%Y%m%d"),
                "last_reprt_at": "Y" if last_reprt_at else "N",
                "page_no": str(page_no),
                "page_count": str(LIST_PAGE_COUNT),
            }
            if corp_code is not None:
                params["corp_code"] = corp_code
            try:
                budget.reserve(1)  # raises BEFORE any network call
            except QuotaExhausted:
                quota_exhausted = True
                break
            payload = client.fetch_json(LIST_ENDPOINT, params)
            pages_fetched += 1
            if payload.vendor_status == VENDOR_STATUS_NO_DATA:
                stored = store.save(
                    ingestion_run_id=run_id,
                    source="dart",
                    endpoint=LIST_ENDPOINT,
                    params=params,
                    payload=payload,
                    directory=settings.l1_dart_filings_dir,
                    filename=f"list_{request_fingerprint(params)[:16]}.json.gz",
                    codec="gzip",
                )
                _record_normalization(conn, stored.id, NORMALIZER_LIST, "no_data", dict(params))
                break
            entries, skipped, total_page = parse_filing_list(payload.body)
            malformed += skipped
            rows_seen += len(entries) + skipped
            revision_token = max((entry.rcept_no for entry in entries), default=None)
            stored = store.save(
                ingestion_run_id=run_id,
                source="dart",
                endpoint=LIST_ENDPOINT,
                params=params,
                payload=payload,
                directory=settings.l1_dart_filings_dir,
                filename=f"list_{request_fingerprint(params)[:16]}.json.gz",
                codec="gzip",
                revision_token=revision_token,
            )
            _record_normalization(
                conn, stored.id, NORMALIZER_LIST, "data", {**params, "rows": len(entries)}
            )
            window_entries.extend(entries)
            if (
                not entries
                or len(entries) < LIST_PAGE_COUNT
                or (total_page is not None and page_no >= total_page)
            ):
                break
            page_no += 1

        # Register the window's filings in chronological order: originals are
        # always in the table before their amendments are linked. A rcept_no
        # repeated WITHIN one window's payload is a duplicate; a rcept_no seen
        # again in a later window was already registered and hits the DB check.
        window_entries.sort(key=lambda entry: (entry.rcept_dt, entry.rcept_no))
        seen_in_window: set[str] = set()
        with conn:
            for entry in window_entries:
                if entry.rcept_no in seen_in_window:
                    duplicates += 1
                    continue
                seen_in_window.add(entry.rcept_no)
                canonical, had_prefix = normalize_report_name(entry.report_nm)
                classified = classify_periodic_report(canonical)
                if classified is None:
                    non_periodic += 1
                    continue
                report_code, business_year = classified
                corp_row = conn.execute(
                    "SELECT id FROM l1b_corporation WHERE corp_code = ?", (entry.corp_code,)
                ).fetchone()
                if corp_row is None:
                    unknown_corp += 1
                    continue
                known = conn.execute(
                    "SELECT 1 FROM l1b_filing WHERE receipt_no = ?", (entry.rcept_no,)
                ).fetchone()
                if known is not None:
                    already_known += 1
                    continue
                amends = (
                    _find_amendment_target(conn, corp_row[0], canonical, entry.rcept_dt)
                    if had_prefix
                    else None
                )
                conn.execute(
                    "INSERT INTO l1b_filing ("
                    " corporation_id, receipt_no, business_year, report_code, report_name,"
                    " accepted_at, is_amendment, amends_receipt_no, created_at"
                    " ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        corp_row[0],
                        entry.rcept_no,
                        business_year,
                        report_code,
                        entry.report_nm,
                        entry.rcept_dt,
                        1 if had_prefix else 0,
                        amends,
                        _utcnow(),
                    ),
                )
                new_filings.append(
                    NewFiling(
                        receipt_no=entry.rcept_no,
                        corp_code=entry.corp_code,
                        report_code=report_code,
                        business_year=business_year,
                        accepted_at=entry.rcept_dt,
                        is_amendment=had_prefix,
                        amends_receipt_no=amends,
                    )
                )

    detail: dict[str, object] = {
        "windows": len(windows),
        "pages_fetched": pages_fetched,
        "rows_seen": rows_seen,
        "new": len(new_filings),
        "already_known": already_known,
        "duplicates_in_payload": duplicates,
        "skipped_malformed": malformed,
        "skipped_non_periodic": non_periodic,
        "skipped_unknown_corp": unknown_corp,
    }
    _finish_run(conn, run_id, "quota_exhausted" if quota_exhausted else "complete", detail)
    return FilingDiscoveryResult(
        pages_fetched=pages_fetched,
        rows_seen=rows_seen,
        new_filings=tuple(new_filings),
        already_known=already_known,
        duplicates_in_payload=duplicates,
        skipped_malformed=malformed,
        skipped_non_periodic=non_periodic,
        skipped_unknown_corp=unknown_corp,
        quota_exhausted=quota_exhausted,
    )
