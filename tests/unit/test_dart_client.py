"""Unit tests for the DART client, call budget, raw store, corplist/company ingestion.

All HTTP is mocked via httpx.MockTransport - no real API calls. Backoff sleeps
and the KST clock are injected, so tests are fully deterministic. Fixtures are
hand-built per the OpenDART spec (.omo/drafts/research/opendart-api.md) and are
refreshed from real responses in the smoke todo.
"""

import gzip
import hashlib
import io
import json
import sqlite3
import zipfile
from collections.abc import Callable
from datetime import date
from pathlib import Path

import httpx
import pytest

from mystock.config import Settings
from mystock.ingestion.dart import (
    CallBudget,
    CompanyIngestResult,
    CompanyParseError,
    CorplistParseError,
    DartClient,
    DartHttpError,
    DartTransportError,
    FetchedPayload,
    QuotaExhausted,
    RawFileIntegrityError,
    RawFileStore,
    UnknownVendorStatus,
    VendorStatusError,
    ingest_company_profiles,
    ingest_corplist,
    parse_company_profile,
    request_fingerprint,
)
from mystock.storage.database import connect
from mystock.storage.migrations import migrate

API_KEY = "unit-test-dart-key-0123456789abcdef"  # fake; must never be persisted
FIXED_DAY = date(2026, 7, 30)


# ---------------------------------------------------------------- helpers


class Router:
    """MockTransport handler dispatching on URL path, recording every request."""

    def __init__(self) -> None:
        self._routes: dict[str, Callable[[httpx.Request], httpx.Response]] = {}
        self.requests: list[httpx.Request] = []

    def add(self, path: str, responder: Callable[[httpx.Request], httpx.Response]) -> "Router":
        self._routes[path] = responder
        return self

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        responder = self._routes.get(request.url.path)
        if responder is None:
            return httpx.Response(404, content=b"no mock route")
        return responder(request)


def json_response(body: bytes, http_status: int = 200) -> Callable[[httpx.Request], httpx.Response]:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(http_status, content=body)

    return respond


def sequence(
    *responders: Callable[[httpx.Request], httpx.Response],
) -> Callable[[httpx.Request], httpx.Response]:
    """Run responders in order; the last one repeats if the sequence is exhausted."""
    iterator = iter(responders)

    def respond(request: httpx.Request) -> httpx.Response:
        return next(iterator, responders[-1])(request)

    return respond


def connect_error(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("simulated connect failure", request=request)


class FakeSleep:
    def __init__(self) -> None:
        self.delays: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


def make_client(router: Router, sleep: FakeSleep | None = None, **kwargs: object) -> DartClient:
    return DartClient(
        API_KEY,
        transport=httpx.MockTransport(router),
        sleep=sleep or FakeSleep(),
        **kwargs,  # type: ignore[arg-type]
    )


def envelope(status: str | None, message: str = "vendor message") -> bytes:
    data: dict[str, str] = {"message": message}
    if status is not None:
        data["status"] = status
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


CORPLIST_XML = """<?xml version="1.0" encoding="UTF-8"?>
<result>
  <list>
    <corp_code>00126380</corp_code>
    <corp_name>삼성전자(주)</corp_name>
    <stock_code>005930</stock_code>
    <modify_date>20240628</modify_date>
  </list>
  <list>
    <corp_code>00164779</corp_code>
    <corp_name>에스케이하이닉스(주)</corp_name>
    <stock_code>000660</stock_code>
    <modify_date>20240628</modify_date>
  </list>
  <list>
    <corp_code>00999999</corp_code>
    <corp_name>비상장테스트(주)</corp_name>
    <stock_code>   </stock_code>
    <modify_date>20240628</modify_date>
  </list>
  <list>
    <corp_code>bad</corp_code>
    <corp_name>깨진엔트리</corp_name>
    <stock_code></stock_code>
    <modify_date>20240628</modify_date>
  </list>
</result>
"""


def corplist_zip(xml: str = CORPLIST_XML) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("CORPCODE.xml", xml)
    return buffer.getvalue()


def company_body(corp_cls: str = "Y", induty_code: str = "26499", acc_mt: str = "12") -> bytes:
    return json.dumps(
        {
            "status": "000",
            "message": "정상",
            "corp_cls": corp_cls,
            "induty_code": induty_code,
            "acc_mt": acc_mt,
            "corp_name": "테스트기업(주)",
            "stock_code": "005930",
        },
        ensure_ascii=False,
    ).encode("utf-8")


def make_settings(tmp_path: Path, budget: int = 19_500) -> Settings:
    return Settings(
        dart_api_key=API_KEY, data_root=tmp_path / "data", daily_api_budget=budget
    )


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    connection = connect(tmp_path / "db" / "mystock.db")
    migrate(connection)
    yield connection
    connection.close()


def seed_corporation(
    conn: sqlite3.Connection, corp_code: str, corp_name: str, stock_code: str | None
) -> int:
    conn.execute(
        "INSERT INTO l1b_corporation (corp_code, corp_name, created_at) VALUES (?, ?, ?)",
        (corp_code, corp_name, "2026-07-30T00:00:00.000Z"),
    )
    corporation_id = conn.execute(
        "SELECT id FROM l1b_corporation WHERE corp_code = ?", (corp_code,)
    ).fetchone()[0]
    if stock_code is not None:
        conn.execute(
            "INSERT INTO l1b_security (corporation_id, stock_code, security_name, created_at)"
            " VALUES (?, ?, ?, ?)",
            (corporation_id, stock_code, corp_name, "2026-07-30T00:00:00.000Z"),
        )
    conn.commit()
    return corporation_id


def company_router(bodies: dict[str, bytes]) -> Router:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=bodies[request.url.params["corp_code"]])

    return Router().add("/api/company.json", respond)


# ------------------------------------------------------------- DartClient


def test_fetch_json_ok_returns_payload_with_exact_bytes() -> None:
    body = company_body()
    router = company_router({"00126380": body})
    client = make_client(router)

    payload = client.fetch_json("company.json", {"corp_code": "00126380"})

    assert payload.vendor_status == "000"
    assert payload.vendor_message == "정상"
    assert payload.http_status == 200
    assert payload.body == body
    assert payload.fingerprint == request_fingerprint({"corp_code": "00126380"})
    # base URL join: /api/company.json, key injected on the wire only
    request = router.requests[0]
    assert request.url.path == "/api/company.json"
    assert request.url.params["crtfc_key"] == API_KEY
    assert "crtfc_key" not in json.dumps(payload.params)


def test_fetch_json_no_data_013_returns_payload_without_retry() -> None:
    router = company_router({"00126380": envelope("013", "조회된 데이타가 없습니다.")})
    client = make_client(router)

    payload = client.fetch_json("company.json", {"corp_code": "00126380"})

    assert payload.vendor_status == "013"
    assert len(router.requests) == 1  # 013 is a final vendor answer, never retried


@pytest.mark.parametrize("status", ["010", "011", "014", "021", "100", "800", "900", "901"])
def test_known_error_statuses_raise_vendor_status_error(status: str) -> None:
    router = company_router({"00126380": envelope(status)})
    client = make_client(router)

    with pytest.raises(VendorStatusError) as excinfo:
        client.fetch_json("company.json", {"corp_code": "00126380"})

    assert excinfo.value.status == status
    assert len(router.requests) == 1  # vendor errors are never retried


def test_status_020_raises_quota_exhausted_without_retry() -> None:
    sleep = FakeSleep()
    router = company_router({"00126380": envelope("020", "한도 초과")})
    client = make_client(router, sleep=sleep)

    with pytest.raises(QuotaExhausted):
        client.fetch_json("company.json", {"corp_code": "00126380"})

    assert len(router.requests) == 1
    assert sleep.delays == []


@pytest.mark.parametrize(
    "body",
    [
        b'{"status": "777", "message": "mystery"}',  # unrecognized status
        b'{"message": "no status field"}',  # missing status field
        b'{"status": "", "message": "blank"}',  # blank status
        b"",  # empty body
        b"this is not json",  # not JSON at all
        b'["not", "an", "object"]',  # JSON but not an object
    ],
    ids=["unknown-777", "missing-status", "blank-status", "empty-body", "not-json", "not-object"],
)
def test_unknown_or_malformed_envelopes_raise_unknown_vendor_status(body: bytes) -> None:
    router = company_router({"00126380": body})
    client = make_client(router)

    with pytest.raises(UnknownVendorStatus):
        client.fetch_json("company.json", {"corp_code": "00126380"})


def test_retry_on_transport_error_then_success_with_exponential_backoff() -> None:
    sleep = FakeSleep()
    router = Router().add(
        "/api/company.json", sequence(connect_error, connect_error, json_response(company_body()))
    )
    client = make_client(router, sleep=sleep)

    payload = client.fetch_json("company.json", {"corp_code": "00126380"})

    assert payload.vendor_status == "000"
    assert len(router.requests) == 3
    assert sleep.delays == [0.5, 1.0]  # backoff_base * 2**attempt


def test_retry_on_5xx_then_success() -> None:
    sleep = FakeSleep()
    router = Router().add(
        "/api/company.json",
        sequence(json_response(b"server exploded", 500), json_response(company_body())),
    )
    client = make_client(router, sleep=sleep)

    payload = client.fetch_json("company.json", {"corp_code": "00126380"})

    assert payload.vendor_status == "000"
    assert len(router.requests) == 2
    assert sleep.delays == [0.5]


def test_retries_exhausted_on_persistent_5xx() -> None:
    sleep = FakeSleep()
    router = Router().add("/api/company.json", json_response(b"still down", 503))
    client = make_client(router, sleep=sleep)

    with pytest.raises(DartHttpError) as excinfo:
        client.fetch_json("company.json", {"corp_code": "00126380"})

    assert excinfo.value.http_status == 503
    assert len(router.requests) == 3  # max_retries total attempts
    assert sleep.delays == [0.5, 1.0]


def test_retries_exhausted_on_persistent_transport_error() -> None:
    router = Router().add("/api/company.json", connect_error)
    client = make_client(router)

    with pytest.raises(DartTransportError):
        client.fetch_json("company.json", {"corp_code": "00126380"})

    assert len(router.requests) == 3


def test_non_5xx_http_error_is_not_retried() -> None:
    router = Router().add("/api/company.json", json_response(b"forbidden", 403))
    client = make_client(router)

    with pytest.raises(DartHttpError) as excinfo:
        client.fetch_json("company.json", {"corp_code": "00126380"})

    assert excinfo.value.http_status == 403
    assert len(router.requests) == 1


def test_timeouts_are_configured() -> None:
    client = make_client(Router())
    timeout = client.timeout
    assert timeout.connect == 10.0
    assert timeout.read == 30.0
    assert timeout.write == 10.0
    assert timeout.pool == 10.0


def test_client_rejects_blank_key() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        DartClient("   ")


# ------------------------------------------------------------- CallBudget


def test_budget_reserve_then_exhaustion() -> None:
    conn = connect(":memory:")
    migrate(conn)
    today = [FIXED_DAY]
    budget = CallBudget(conn, "dart", daily_budget=2, today=lambda: today[0])

    assert budget.reserve(1) == 1  # remaining after reserve
    assert budget.reserve(1) == 0
    with pytest.raises(QuotaExhausted):
        budget.reserve(1)

    row = conn.execute(
        "SELECT reserved_calls, hard_limit FROM meta_api_quota_day WHERE source = 'dart'"
    ).fetchone()
    assert row == (2, 2)
    assert budget.remaining() == 0
    conn.close()


def test_budget_rolls_over_at_new_kst_date() -> None:
    conn = connect(":memory:")
    migrate(conn)
    today = [FIXED_DAY]
    budget = CallBudget(conn, "dart", daily_budget=2, today=lambda: today[0])
    budget.reserve(2)

    today[0] = date(2026, 7, 31)
    budget.reserve(1)  # new day: fresh allowance

    rows = conn.execute(
        "SELECT quota_date, reserved_calls FROM meta_api_quota_day ORDER BY quota_date"
    ).fetchall()
    assert rows == [("2026-07-30", 2), ("2026-07-31", 1)]
    conn.close()


def test_budget_rejects_invalid_config() -> None:
    conn = connect(":memory:")
    migrate(conn)
    with pytest.raises(ValueError, match="positive"):
        CallBudget(conn, "dart", daily_budget=0)
    with pytest.raises(ValueError, match="hard limit"):
        CallBudget(conn, "dart", daily_budget=20_001)
    conn.close()


def test_budget_default_matches_settings(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    assert settings.daily_api_budget == 19_500  # headroom under the 20k vendor limit


# ----------------------------------------------------------- RawFileStore


def _insert_run(conn: sqlite3.Connection) -> int:
    conn.execute(
        "INSERT INTO l1a_ingestion_run (id, source, kind, started_at)"
        " VALUES (1, 'dart', 'financials', '2026-07-30T00:00:00.000Z')"
    )
    conn.commit()
    return 1


def _payload(body: bytes, endpoint: str = "fnlttSinglAcntAll.json") -> FetchedPayload:
    return FetchedPayload(
        endpoint=endpoint,
        params={"corp_code": "00126380", "bsns_year": "2025", "reprt_code": "11011"},
        body=body,
        http_status=200,
        vendor_status="000",
        vendor_message="OK",
        requested_at="2026-07-30T00:00:01.000Z",
        received_at="2026-07-30T00:00:02.000Z",
    )


def test_raw_store_gzip_roundtrip_sha256_over_pre_gzip_bytes(conn, tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    store = RawFileStore(conn)
    run_id = _insert_run(conn)
    body = json.dumps(
        {"status": "000", "list": [{"account_nm": "매출액"}]}, ensure_ascii=False
    ).encode("utf-8")
    # financials/<corp_code>/<year>/<reprt>_<fs>.json.gz layout convention
    directory = settings.l1_dart_financials_dir / "00126380" / "2025"

    stored = store.save(
        ingestion_run_id=run_id,
        source="dart",
        endpoint="fnlttSinglAcntAll.json",
        params={"corp_code": "00126380", "bsns_year": "2025", "reprt_code": "11011"},
        payload=_payload(body),
        directory=directory,
        filename="11011_CFS.json.gz",
        codec="gzip",
    )

    # payload_sha256 is over the ORIGINAL (pre-gzip) bytes
    assert stored.payload_sha256 == hashlib.sha256(body).hexdigest()
    assert stored.file_path == directory / "11011_CFS.json.gz"
    assert gzip.decompress(stored.file_path.read_bytes()) == body
    assert store.load_bytes(stored) == body

    row = conn.execute(
        "SELECT storage_codec, request_json, payload_sha256 FROM l1a_raw_file WHERE id = ?",
        (int(stored.id),),
    ).fetchone()
    assert row[0] == "gzip"
    assert API_KEY not in row[1]  # sanitized params only
    assert row[2] == stored.payload_sha256


def test_raw_store_gzip_is_deterministic(conn, tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    store = RawFileStore(conn)
    run_id = _insert_run(conn)
    body = b'{"status":"000"}'

    paths = []
    for name in ("a.json.gz", "b.json.gz"):
        stored = store.save(
            ingestion_run_id=run_id,
            source="dart",
            endpoint="company.json",
            params={"corp_code": name},  # distinct fingerprint per row
            payload=_payload(body, endpoint="company.json"),
            directory=settings.l1_dart_company_dir,
            filename=name,
            codec="gzip",
        )
        paths.append(stored.file_path)
    assert paths[0].read_bytes() == paths[1].read_bytes()  # mtime=0 header


def test_raw_store_identity_codec_preserves_exact_bytes(conn, tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    store = RawFileStore(conn)
    run_id = _insert_run(conn)
    body = corplist_zip()

    stored = store.save(
        ingestion_run_id=run_id,
        source="dart",
        endpoint="corpCode.xml",
        params={},
        payload=_payload(body, endpoint="corpCode.xml"),
        directory=settings.l1_dart_corplist_dir,
        filename="corpCode_20260730.zip",
        codec="identity",
    )

    assert stored.file_path.read_bytes() == body  # byte-exact preservation
    assert store.load_bytes(stored) == body


def test_raw_store_detects_tampered_file(conn, tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    store = RawFileStore(conn)
    run_id = _insert_run(conn)
    stored = store.save(
        ingestion_run_id=run_id,
        source="dart",
        endpoint="company.json",
        params={"corp_code": "00126380"},
        payload=_payload(b'{"status":"000"}', endpoint="company.json"),
        directory=settings.l1_dart_company_dir,
        filename="00126380.json.gz",
        codec="gzip",
    )

    stored.file_path.write_bytes(gzip.compress(b"tampered", mtime=0))

    with pytest.raises(RawFileIntegrityError):
        store.load_bytes(stored)


# -------------------------------------------------------- corplist ingest


def _corplist_setup(conn, tmp_path: Path, body: bytes | None = None) -> tuple:
    settings = make_settings(tmp_path)
    router = Router().add("/api/corpCode.xml", json_response(body or corplist_zip()))
    client = make_client(router)
    store = RawFileStore(conn)
    return settings, router, client, store


def test_corplist_ingest_happy_path(conn, tmp_path: Path) -> None:
    settings, router, client, store = _corplist_setup(conn, tmp_path)

    result = ingest_corplist(conn, client, store, settings, today=FIXED_DAY)

    assert result.corporations_upserted == 3
    assert result.securities_upserted == 2  # blank stock_code -> no security row
    assert result.skipped_malformed == 1  # 'bad' corp_code counted, not silently dropped
    assert result.from_cache is False

    corporations = conn.execute(
        "SELECT corp_code, corp_name FROM l1b_corporation ORDER BY corp_code"
    ).fetchall()
    assert [code for code, _ in corporations] == ["00126380", "00164779", "00999999"]
    securities = conn.execute(
        "SELECT stock_code, security_name FROM l1b_security ORDER BY stock_code"
    ).fetchall()
    assert [code for code, _ in securities] == ["000660", "005930"]
    # non-listed corporation has no security
    unlisted_id = conn.execute(
        "SELECT id FROM l1b_corporation WHERE corp_code = '00999999'"
    ).fetchone()[0]
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM l1b_security WHERE corporation_id = ?", (unlisted_id,)
        ).fetchone()[0]
        == 0
    )

    # raw preserved byte-exact under corplist/corpCode_<yyyymmdd>.zip, codec identity
    raw_path = settings.l1_dart_corplist_dir / "corpCode_20260730.zip"
    assert raw_path.read_bytes() == corplist_zip()
    row = conn.execute(
        "SELECT storage_codec, endpoint, vendor_status, request_json, payload_sha256"
        " FROM l1a_raw_file WHERE id = ?",
        (int(result.raw_file_id),),
    ).fetchone()
    assert row[0] == "identity"
    assert row[1] == "corpCode.xml"
    assert row[3] == "{}"  # no params, no key
    assert row[4] == hashlib.sha256(corplist_zip()).hexdigest()

    # normalization + run bookkeeping
    assert (
        conn.execute(
            "SELECT outcome FROM l1a_normalization_run WHERE raw_file_id = ?",
            (int(result.raw_file_id),),
        ).fetchone()[0]
        == "data"
    )
    assert (
        conn.execute("SELECT outcome FROM l1a_ingestion_run WHERE kind = 'corplist'").fetchone()[0]
        == "complete"
    )
    assert len(router.requests) == 1


def test_corplist_rerun_uses_cache_without_second_network_call(conn, tmp_path: Path) -> None:
    settings, router, client, store = _corplist_setup(conn, tmp_path)

    first = ingest_corplist(conn, client, store, settings, today=FIXED_DAY)
    second = ingest_corplist(conn, client, store, settings, today=FIXED_DAY)

    assert len(router.requests) == 1  # no second download
    assert second.from_cache is True
    assert second.raw_file_id == first.raw_file_id
    assert conn.execute("SELECT COUNT(*) FROM l1b_corporation").fetchone()[0] == 3
    # only one budget call was ever reserved
    assert conn.execute("SELECT reserved_calls FROM meta_api_quota_day").fetchone()[0] == 1


def test_corplist_corrupt_zip_preserves_raw_and_records_error(conn, tmp_path: Path) -> None:
    corrupt = b"this is definitely not a zip file"
    settings, router, client, store = _corplist_setup(conn, tmp_path, body=corrupt)

    with pytest.raises(CorplistParseError):
        ingest_corplist(conn, client, store, settings, today=FIXED_DAY)

    # raw bytes preserved on disk and registered before the failure
    raw_row = conn.execute("SELECT file_path, payload_sha256 FROM l1a_raw_file").fetchone()
    assert Path(raw_row[0]).read_bytes() == corrupt
    assert raw_row[1] == hashlib.sha256(corrupt).hexdigest()
    assert conn.execute("SELECT outcome FROM l1a_normalization_run").fetchone()[0] == "error"
    assert conn.execute("SELECT outcome FROM l1a_ingestion_run").fetchone()[0] == "failed"
    assert conn.execute("SELECT COUNT(*) FROM l1b_corporation").fetchone()[0] == 0


def test_corplist_vendor_020_aborts_without_raw(conn, tmp_path: Path) -> None:
    settings, router, client, store = _corplist_setup(conn, tmp_path, body=envelope("020"))

    with pytest.raises(QuotaExhausted):
        ingest_corplist(conn, client, store, settings, today=FIXED_DAY)

    assert conn.execute("SELECT COUNT(*) FROM l1a_raw_file").fetchone()[0] == 0
    assert conn.execute("SELECT outcome FROM l1a_ingestion_run").fetchone()[0] == "quota_exhausted"
    assert len(router.requests) == 1


# -------------------------------------------------------- company ingest


def _company_setup(conn, tmp_path: Path, bodies: dict[str, bytes], budget: int = 19_500):
    settings = make_settings(tmp_path, budget=budget)
    router = company_router(bodies)
    client = make_client(router)
    store = RawFileStore(conn)
    return settings, router, client, store


def test_company_ingest_loads_profiles_and_preserves_raw(conn, tmp_path: Path) -> None:
    seed_corporation(conn, "00126380", "삼성전자(주)", "005930")
    seed_corporation(conn, "00164779", "에스케이하이닉스(주)", "000660")
    seed_corporation(conn, "00999999", "비상장테스트(주)", None)  # not a target
    bodies = {
        "00126380": company_body("Y", "26499", "12"),
        "00164779": company_body("K", "26111", "3"),
    }
    settings, router, client, store = _company_setup(conn, tmp_path, bodies)

    result = ingest_company_profiles(conn, client, store, settings)

    assert result == CompanyIngestResult(
        targets=2, profiles_upserted=2, no_data=0, errors=0, cached=0, fetched=2,
        quota_exhausted=False,
    )
    profiles = dict(
        conn.execute(
            "SELECT c.corp_code, p.corp_class || '|' || p.industry_code || '|' || p.fiscal_month"
            " FROM l1b_corporation_profile p JOIN l1b_corporation c ON c.id = p.corporation_id"
        ).fetchall()
    )
    assert profiles == {"00126380": "Y|26499|12", "00164779": "K|26111|3"}

    # raw preserved under company/<corp_code>.json.gz; sha256 over pre-gzip bytes
    for corp_code, body in bodies.items():
        path = settings.l1_dart_company_dir / f"{corp_code}.json.gz"
        assert gzip.decompress(path.read_bytes()) == body
        row = conn.execute(
            "SELECT payload_sha256, storage_codec, request_json FROM l1a_raw_file"
            " WHERE file_path = ?",
            (str(path),),
        ).fetchone()
        assert row[0] == hashlib.sha256(body).hexdigest()
        assert row[1] == "gzip"
        assert API_KEY not in row[2]

    # budget consumed: one reserved call per fetched profile
    assert conn.execute("SELECT reserved_calls FROM meta_api_quota_day").fetchone()[0] == 2
    assert (
        conn.execute("SELECT outcome FROM l1a_ingestion_run WHERE kind = 'company'").fetchone()[0]
        == "complete"
    )
    # key was injected on the wire exactly once per request
    assert [r.url.params["crtfc_key"] for r in router.requests] == [API_KEY, API_KEY]


def test_company_rerun_uses_cache_without_new_network_calls(conn, tmp_path: Path) -> None:
    seed_corporation(conn, "00126380", "삼성전자(주)", "005930")
    seed_corporation(conn, "00164779", "에스케이하이닉스(주)", "000660")
    bodies = {"00126380": company_body(), "00164779": company_body("K", "26111", "3")}
    settings, router, client, store = _company_setup(conn, tmp_path, bodies)

    first = ingest_company_profiles(conn, client, store, settings)
    second = ingest_company_profiles(conn, client, store, settings)

    assert len(router.requests) == 2  # all from the first run
    assert first.fetched == 2 and first.cached == 0
    assert second.fetched == 0 and second.cached == 2
    assert second.profiles_upserted == 2  # idempotent re-normalization from stored bytes
    assert conn.execute("SELECT COUNT(*) FROM l1b_corporation_profile").fetchone()[0] == 2
    assert conn.execute("SELECT reserved_calls FROM meta_api_quota_day").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM l1a_normalization_run").fetchone()[0] == 2


def test_company_013_records_no_data_and_continues(conn, tmp_path: Path) -> None:
    seed_corporation(conn, "00126380", "삼성전자(주)", "005930")
    seed_corporation(conn, "00164779", "에스케이하이닉스(주)", "000660")
    bodies = {
        "00126380": envelope("013", "조회된 데이타가 없습니다."),
        "00164779": company_body("K", "26111", "3"),
    }
    settings, router, client, store = _company_setup(conn, tmp_path, bodies)

    result = ingest_company_profiles(conn, client, store, settings)

    assert result.no_data == 1 and result.profiles_upserted == 1
    assert result.quota_exhausted is False
    assert conn.execute("SELECT COUNT(*) FROM l1b_corporation_profile").fetchone()[0] == 1
    no_data_raw = conn.execute(
        "SELECT n.outcome FROM l1a_normalization_run n"
        " JOIN l1a_raw_file r ON r.id = n.raw_file_id WHERE r.vendor_status = '013'"
    ).fetchone()
    assert no_data_raw[0] == "no_data"
    # the 013 response itself is preserved (cached no_data for future runs)
    path_013 = settings.l1_dart_company_dir / "00126380.json.gz"
    assert path_013.exists()


def test_company_budget_exhaustion_blocks_before_any_network_call(conn, tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    seed_corporation(conn, "00126380", "삼성전자(주)", "005930")
    conn.execute(
        "INSERT INTO meta_api_quota_day (source, quota_date, reserved_calls, hard_limit)"
        " VALUES ('dart', '2026-07-30', 19500, 19500)"
    )
    conn.commit()
    router = company_router({"00126380": company_body()})
    client = make_client(router)
    store = RawFileStore(conn)

    result = ingest_company_profiles(conn, client, store, settings, today=FIXED_DAY)

    assert result.quota_exhausted is True
    assert result.fetched == 0
    assert router.requests == []  # blocked BEFORE the network
    assert (
        conn.execute("SELECT outcome FROM l1a_ingestion_run WHERE kind = 'company'").fetchone()[0]
        == "quota_exhausted"
    )


def test_company_loop_stops_cleanly_when_budget_runs_out_mid_run(conn, tmp_path: Path) -> None:
    seed_corporation(conn, "00126380", "삼성전자(주)", "005930")
    seed_corporation(conn, "00164779", "에스케이하이닉스(주)", "000660")
    bodies = {"00126380": company_body(), "00164779": company_body("K")}
    settings, router, client, store = _company_setup(conn, tmp_path, bodies, budget=1)

    result = ingest_company_profiles(conn, client, store, settings, today=FIXED_DAY)

    assert result.quota_exhausted is True
    assert result.fetched == 1  # corp order is by corp_code: 00126380 first
    assert len(router.requests) == 1
    assert router.requests[0].url.params["corp_code"] == "00126380"
    # partial progress preserved; a rerun would resume with the remaining corp
    assert conn.execute("SELECT COUNT(*) FROM l1b_corporation_profile").fetchone()[0] == 1


def test_company_fatal_key_status_aborts_run(conn, tmp_path: Path) -> None:
    seed_corporation(conn, "00126380", "삼성전자(주)", "005930")
    settings, router, client, store = _company_setup(
        conn, tmp_path, {"00126380": envelope("010", "미등록 키")}
    )

    with pytest.raises(VendorStatusError) as excinfo:
        ingest_company_profiles(conn, client, store, settings)

    assert excinfo.value.status == "010"
    assert (
        conn.execute("SELECT outcome FROM l1a_ingestion_run WHERE kind = 'company'").fetchone()[0]
        == "failed"
    )


def test_company_nonfatal_vendor_error_skips_corp_and_continues(conn, tmp_path: Path) -> None:
    seed_corporation(conn, "00126380", "삼성전자(주)", "005930")
    seed_corporation(conn, "00164779", "에스케이하이닉스(주)", "000660")
    bodies = {"00126380": envelope("014", "파일 없음"), "00164779": company_body("K")}
    settings, router, client, store = _company_setup(conn, tmp_path, bodies)

    result = ingest_company_profiles(conn, client, store, settings)

    assert result.errors == 1 and result.profiles_upserted == 1
    assert result.quota_exhausted is False
    assert conn.execute("SELECT COUNT(*) FROM l1b_corporation_profile").fetchone()[0] == 1


# ------------------------------------------------------ parser unit cases


def test_parse_company_profile_field_edges() -> None:
    assert parse_company_profile(company_body(acc_mt="")).fiscal_month is None
    assert parse_company_profile(company_body(acc_mt="13")).fiscal_month is None
    assert parse_company_profile(company_body(acc_mt="abc")).fiscal_month is None
    assert parse_company_profile(company_body(acc_mt="6")).fiscal_month == 6

    with pytest.raises(CompanyParseError):
        parse_company_profile(b"not json")
    with pytest.raises(CompanyParseError):
        parse_company_profile(b"[1, 2, 3]")
