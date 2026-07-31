"""Integration coverage for the bootstrap orchestrator (plan todo 7).

Fake client = httpx.MockTransport; no real network. The router hard-asserts
that bootstrap only ever calls fnlttSinglAcntAll.json (list.json is
update-only). Scenarios: full cartesian completion (+ idempotent rerun),
crash mid-run -> resume with zero duplicate calls, quota exhaustion -> clean
stop with remaining work preserved -> next-day resume, individual failures
recorded while the loop continues, consecutive-failure abort, and the
stale-state edge: quota hit between the CFS 013 raw and the OFS fallback.
"""

import json
import sqlite3
from collections import Counter
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from mystock.config import Settings
from mystock.ingestion.dart import DartClient, RawFileStore
from mystock.ingestion.service import BootstrapResult, bootstrap_dart
from mystock.storage.database import connect
from mystock.storage.migrations import migrate

API_KEY = "bootstrap-test-key-not-real"
FIXED_DAY = date(2026, 7, 30)
YEARS = (2024, 2025)
REPRT_CODES = ("11013", "11012", "11014", "11011")
TARGET_CORPS = tuple(f"0000000{i}" for i in range(1, 6))
CONTROL_CORPS = ("10000001", "10000002", "10000003")
SLOT_COUNT = len(TARGET_CORPS) * len(YEARS) * len(REPRT_CODES)  # 40

FIXTURE = (
    Path(__file__).parents[1] / "fixtures" / "raw" / "dart_fnltt_annual_11011.json"
).read_bytes()
NO_DATA = json.dumps(
    {"status": "013", "message": "조회된 데이타가 없습니다."}, ensure_ascii=False
).encode()


def _statement_payload(corp_code: str, year: str, reprt_code: str, receipt_suffix: int) -> bytes:
    """Fixture statement rewritten to the requested slot with a unique rcept_no.

    Rewriting matters: normalization validates corp_code against the request,
    and filing.receipt_no is UNIQUE - replaying the verbatim fixture for two
    slots would collide receipts and silently merge filings.
    """
    data = json.loads(FIXTURE)
    receipt_no = f"9{receipt_suffix:013d}"
    for row in data["list"]:
        row["rcept_no"] = receipt_no
        row["corp_code"] = corp_code
        row["bsns_year"] = year
        row["reprt_code"] = reprt_code
    return json.dumps(data, ensure_ascii=False).encode()


class BootstrapRouter:
    """Fake DART endpoint: fnlttSinglAcntAll only - any other path fails the test."""

    def __init__(self) -> None:
        self.requests: list[dict[str, str]] = []
        self.fail_corp_codes: set[str] = set()
        self.cfs_no_data_slots: set[tuple[str, str, str]] = set()
        self.crash_on_request: int | None = None  # 1-based request number; crashes once
        self._responded = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/fnlttSinglAcntAll.json", (
            f"bootstrap must never call {request.url.path} (list.json is update-only)"
        )
        params = {
            key: request.url.params[key]
            for key in ("corp_code", "bsns_year", "reprt_code", "fs_div")
        }
        self.requests.append(params)
        if self.crash_on_request is not None and len(self.requests) == self.crash_on_request:
            self.crash_on_request = None
            raise RuntimeError("simulated crash")
        if params["corp_code"] in self.fail_corp_codes:
            raise httpx.ConnectError("simulated outage", request=request)
        slot = (params["corp_code"], params["bsns_year"], params["reprt_code"])
        if params["fs_div"] == "CFS" and slot in self.cfs_no_data_slots:
            return httpx.Response(200, content=NO_DATA)
        self._responded += 1
        return httpx.Response(200, content=_statement_payload(*slot, self._responded))


def _slot_tuples(router: BootstrapRouter) -> list[tuple[str, str, str, str]]:
    return [
        (r["corp_code"], r["bsns_year"], r["reprt_code"], r["fs_div"]) for r in router.requests
    ]


def _settings(tmp_path: Path, daily_budget: int = 1000) -> Settings:
    data_root = tmp_path / "data"
    raw_root = data_root / "l1_raw"
    return Settings(
        dart_api_key=SecretStr(API_KEY),
        daily_api_budget=daily_budget,
        data_root=data_root,
        db_path=data_root / "db" / "mystock.db",
        l1_raw_dir=raw_root,
        l1_dart_corplist_dir=raw_root / "dart" / "corplist",
        l1_dart_financials_dir=raw_root / "dart" / "financials",
        l1_dart_filings_dir=raw_root / "dart" / "filings",
        l1_dart_company_dir=raw_root / "dart" / "company",
        l1_market_snapshots_dir=raw_root / "market" / "snapshots",
        l1_market_ohlcv_dir=raw_root / "market" / "ohlcv",
    )


def _seed_universe(conn: sqlite3.Connection) -> None:
    """5 target corps (Y/K, listed) + 3 control corps that must be excluded."""
    now = "2026-07-30T00:00:00.000Z"
    with conn:
        for index, corp_code in enumerate(TARGET_CORPS, start=1):
            corp_class = "Y" if index % 2 == 1 else "K"
            cursor = conn.execute(
                "INSERT INTO l1b_corporation (corp_code, corp_name, created_at) VALUES (?, ?, ?)",
                (corp_code, f"대상기업{index}", now),
            )
            corporation_id = cursor.lastrowid
            conn.execute(
                "INSERT INTO l1b_security (corporation_id, stock_code, security_name, created_at)"
                " VALUES (?, ?, ?, ?)",
                (corporation_id, f"{index:06d}", f"대상기업{index}", now),
            )
            conn.execute(
                "INSERT INTO l1b_corporation_profile ("
                " corporation_id, corp_class, industry_code, fiscal_month, updated_at"
                " ) VALUES (?, ?, ?, ?, ?)",
                (corporation_id, corp_class, "26111", 12, now),
            )
        # Controls: KONEX class with stock, Y class without a security (no
        # stock_code), and stock without any profile row.
        for index, (corp_code, kind) in enumerate(
            zip(CONTROL_CORPS, ("konex", "no_security", "no_profile"), strict=True), start=1
        ):
            cursor = conn.execute(
                "INSERT INTO l1b_corporation (corp_code, corp_name, created_at) VALUES (?, ?, ?)",
                (corp_code, f"제외기업-{kind}", now),
            )
            corporation_id = cursor.lastrowid
            if kind != "no_security":
                conn.execute(
                    "INSERT INTO l1b_security"
                    " (corporation_id, stock_code, security_name, created_at)"
                    " VALUES (?, ?, ?, ?)",
                    (corporation_id, f"9000{index:02d}", f"제외기업-{kind}", now),
                )
            if kind != "no_profile":
                conn.execute(
                    "INSERT INTO l1b_corporation_profile (corporation_id, corp_class, updated_at)"
                    " VALUES (?, ?, ?)",
                    (corporation_id, "N" if kind == "konex" else "Y", now),
                )


@pytest.fixture
def db_conn(tmp_path: Path):
    conn = connect(tmp_path / "db" / "mystock.db")
    migrate(conn)
    _seed_universe(conn)
    yield conn
    conn.close()


def _run_bootstrap(
    conn: sqlite3.Connection,
    tmp_path: Path,
    router: BootstrapRouter,
    *,
    budget: int = 1000,
    today: date = FIXED_DAY,
    progress: Callable[[str], None] | None = None,
) -> BootstrapResult:
    settings = _settings(tmp_path, daily_budget=budget)
    client = DartClient(API_KEY, transport=httpx.MockTransport(router), sleep=lambda _s: None)
    try:
        return bootstrap_dart(
            conn,
            client,
            RawFileStore(conn),
            settings,
            start_year=YEARS[0],
            end_year=YEARS[-1],
            today=today,
            progress=progress,
        )
    finally:
        client.close()


def test_bootstrap_completes_full_cartesian_and_rerun_is_noop(
    db_conn: sqlite3.Connection, tmp_path: Path
) -> None:
    router = BootstrapRouter()
    progress: list[str] = []

    result = _run_bootstrap(db_conn, tmp_path, router, progress=progress.append)

    assert result.targets == len(TARGET_CORPS)
    assert result.years == YEARS
    assert result.reprt_codes == REPRT_CODES
    assert result.total_slots == SLOT_COUNT
    assert result.already_collected == 0
    assert result.completed == SLOT_COUNT
    assert result.fetched == SLOT_COUNT and result.cached == 0
    assert result.failures == 0 and result.remaining == 0
    assert not result.quota_exhausted and not result.aborted
    assert db_conn.execute(
        "SELECT kind, outcome FROM l1a_ingestion_run WHERE id = ?", (result.run_id,)
    ).fetchone() == ("bootstrap", "complete")

    # Every slot requested exactly once, CFS only, fnlttSinglAcntAll only
    # (the router itself hard-asserts the endpoint - list.json is never called).
    seen = _slot_tuples(router)
    assert len(seen) == SLOT_COUNT and len(set(seen)) == SLOT_COUNT
    assert {slot[3] for slot in seen} == {"CFS"}
    assert not any(slot[0] in CONTROL_CORPS for slot in seen)

    # Full coverage: one filing per (corp, year, reprt) slot.
    rows = db_conn.execute(
        "SELECT c.corp_code, f.business_year, f.report_code FROM l1b_filing f"
        " JOIN l1b_corporation c ON c.id = f.corporation_id"
    ).fetchall()
    assert set(rows) == {
        (corp, str(year), reprt)
        for corp in TARGET_CORPS
        for year in YEARS
        for reprt in REPRT_CODES
    }
    assert db_conn.execute("SELECT COUNT(*) FROM l1a_raw_file").fetchone()[0] == SLOT_COUNT
    assert db_conn.execute(
        "SELECT COUNT(*) FROM l1a_normalization_run WHERE outcome = 'data'"
    ).fetchone()[0] == SLOT_COUNT
    assert any(line.startswith("bootstrap complete") for line in progress)

    # Rerun: every slot already collected -> zero new network calls.
    second = _run_bootstrap(db_conn, tmp_path, router)
    assert second.already_collected == SLOT_COUNT
    assert second.completed == 0 and second.fetched == 0 and second.remaining == 0
    assert len(router.requests) == SLOT_COUNT


def test_crash_mid_run_resumes_with_zero_duplicate_calls(
    db_conn: sqlite3.Connection, tmp_path: Path
) -> None:
    router = BootstrapRouter()
    router.crash_on_request = 13  # 12 slots committed, then the process "dies"

    with pytest.raises(RuntimeError, match="simulated crash"):
        _run_bootstrap(db_conn, tmp_path, router)

    assert len(router.requests) == 13
    assert db_conn.execute("SELECT COUNT(*) FROM l1a_raw_file").fetchone()[0] == 12
    assert db_conn.execute(
        "SELECT outcome FROM l1a_ingestion_run WHERE kind = 'bootstrap'"
    ).fetchone() == ("failed",)

    resumed = _run_bootstrap(db_conn, tmp_path, router)

    assert resumed.already_collected == 12
    assert resumed.completed == SLOT_COUNT - 12
    assert resumed.fetched == SLOT_COUNT - 12
    assert resumed.remaining == 0
    # Zero duplicate calls: the crashed slot is the only tuple ever re-requested
    # (its first attempt died before any raw was committed).
    counts = Counter(_slot_tuples(router))
    crashed_slot = _slot_tuples(router)[12]
    assert len(counts) == SLOT_COUNT
    assert counts[crashed_slot] == 2
    assert all(count == 1 for slot, count in counts.items() if slot != crashed_slot)
    assert db_conn.execute("SELECT COUNT(*) FROM l1b_filing").fetchone()[0] == SLOT_COUNT


def test_quota_exhaustion_stops_cleanly_and_next_day_resume_finishes(
    db_conn: sqlite3.Connection, tmp_path: Path
) -> None:
    router = BootstrapRouter()
    progress: list[str] = []

    result = _run_bootstrap(db_conn, tmp_path, router, budget=10, progress=progress.append)

    assert result.quota_exhausted and not result.aborted
    assert result.completed == 10 and result.fetched == 10
    assert result.remaining == SLOT_COUNT - 10
    assert db_conn.execute(
        "SELECT outcome FROM l1a_ingestion_run WHERE id = ?", (result.run_id,)
    ).fetchone() == ("quota_exhausted",)
    # Terminal output says "paused" with an ETA - never a misleading success.
    assert any(
        line.startswith("bootstrap paused") and "ETA" in line and "remain" in line
        for line in progress
    )
    assert not any(line.startswith("bootstrap complete") for line in progress)

    next_day = FIXED_DAY + timedelta(days=1)
    resumed = _run_bootstrap(db_conn, tmp_path, router, budget=100, today=next_day)

    assert not resumed.quota_exhausted and not resumed.aborted
    assert resumed.already_collected == 10
    assert resumed.completed == SLOT_COUNT - 10
    assert resumed.remaining == 0
    # Daily budgets persisted per KST date: spreading over days is visible.
    assert db_conn.execute(
        "SELECT quota_date, reserved_calls FROM meta_api_quota_day ORDER BY quota_date"
    ).fetchall() == [(FIXED_DAY.isoformat(), 10), (next_day.isoformat(), SLOT_COUNT - 10)]
    counts = Counter(_slot_tuples(router))
    assert len(counts) == SLOT_COUNT
    assert all(count == 1 for count in counts.values())


def test_individual_failures_are_recorded_and_resume_collects_failed_slots(
    db_conn: sqlite3.Connection, tmp_path: Path
) -> None:
    router = BootstrapRouter()
    failed_corp = TARGET_CORPS[2]
    router.fail_corp_codes.add(failed_corp)  # transport error on every attempt

    result = _run_bootstrap(db_conn, tmp_path, router)

    failed_slots = len(YEARS) * len(REPRT_CODES)
    assert result.completed == SLOT_COUNT - failed_slots
    assert result.failures == failed_slots
    assert not result.aborted  # 8 consecutive failures < 10: the loop continued
    assert result.remaining == failed_slots
    assert result.failure_samples and failed_corp in result.failure_samples[0]
    # Each failed slot has its own failed l1a_ingestion_run record.
    assert db_conn.execute(
        "SELECT COUNT(*) FROM l1a_ingestion_run WHERE kind = 'financials' AND outcome = 'failed'"
    ).fetchone()[0] == failed_slots
    assert db_conn.execute(
        "SELECT outcome FROM l1a_ingestion_run WHERE id = ?", (result.run_id,)
    ).fetchone() == ("complete",)

    router.fail_corp_codes.clear()
    resumed = _run_bootstrap(db_conn, tmp_path, router)

    assert resumed.already_collected == SLOT_COUNT - failed_slots
    assert resumed.completed == failed_slots and resumed.failures == 0
    assert resumed.remaining == 0
    # Healthy slots were never re-requested; each failed slot took 3 transport
    # attempts in run 1 (retries) + 1 successful call after the fix.
    counts = Counter(_slot_tuples(router))
    assert len(counts) == SLOT_COUNT
    for slot, count in counts.items():
        assert count == (4 if slot[0] == failed_corp else 1), (slot, count)
    assert db_conn.execute("SELECT COUNT(*) FROM l1b_filing").fetchone()[0] == SLOT_COUNT


def test_ten_consecutive_failures_abort_the_run(
    db_conn: sqlite3.Connection, tmp_path: Path
) -> None:
    router = BootstrapRouter()
    router.fail_corp_codes.update(TARGET_CORPS)  # everything fails
    progress: list[str] = []

    result = _run_bootstrap(db_conn, tmp_path, router, progress=progress.append)

    assert result.aborted and not result.quota_exhausted
    assert result.failures == 10 and result.completed == 0
    assert result.remaining == SLOT_COUNT
    # 10 slots x 3 transport attempts; no 11th slot was attempted.
    assert len(router.requests) == 30
    assert db_conn.execute(
        "SELECT outcome FROM l1a_ingestion_run WHERE id = ?", (result.run_id,)
    ).fetchone() == ("failed",)
    assert any(line.startswith("bootstrap aborted") for line in progress)


def test_quota_hit_mid_ofs_fallback_resumes_without_duplicate_cfs_call(
    db_conn: sqlite3.Connection, tmp_path: Path
) -> None:
    router = BootstrapRouter()
    # Year-DESC order: 2025 slots (5 corps x 4 reprt = 20) first, then 2024;
    # corp 3's (2024, 11013) is slot 29.
    fallback_slot = (TARGET_CORPS[2], "2024", "11013")
    router.cfs_no_data_slots.add(fallback_slot)

    # Budget 29: 28 slots complete, slot 29 stores its CFS 013 raw and then
    # dies on the OFS budget reserve - interrupted mid-fallback.
    result = _run_bootstrap(db_conn, tmp_path, router, budget=29)

    assert result.quota_exhausted
    assert result.completed == 28
    assert db_conn.execute("SELECT COUNT(*) FROM l1a_raw_file").fetchone()[0] == 29

    next_day = FIXED_DAY + timedelta(days=1)
    resumed = _run_bootstrap(db_conn, tmp_path, router, budget=100, today=next_day)

    assert resumed.remaining == 0
    assert resumed.completed == SLOT_COUNT - 28
    assert resumed.fetched == SLOT_COUNT - 28  # 11 fresh slots + 1 OFS leg
    assert resumed.cached == 1  # the interrupted slot's CFS replayed from cache
    counts = Counter(_slot_tuples(router))
    # 40 CFS requests + 1 OFS request, all distinct: no duplicate anywhere.
    assert len(counts) == SLOT_COUNT + 1
    assert all(count == 1 for count in counts.values())
    assert (*fallback_slot, "OFS") in counts
    assert db_conn.execute(
        "SELECT f.statement_scope FROM l1b_filing f"
        " JOIN l1b_corporation c ON c.id = f.corporation_id"
        " WHERE c.corp_code = ? AND f.business_year = ? AND f.report_code = ?",
        fallback_slot,
    ).fetchone() == ("OFS",)
