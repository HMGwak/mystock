"""End-to-end cycle + real-API smoke (plan todo 17).

Offline e2e (default test runs): fixture raw payloads -> ingest -> compute ->
screen on a tmp data_root, with hand-calculated expectations:

- Samsung-like fixture corp (dart_fnltt_e2e_samsung_like_11011.json, 천원):
    ROE = 26,500,000 / ((344,900,000 + 318,700,000) / 2) = 26,500,000 / 331,800,000
    debt_ratio = 98,700,000 / 344,900,000
    current_ratio = 250,000,000 / 100,000,000 = 2.5
    FCF = 45,100,000 - |-38,500,000| = 6,600,000 (> 0)
    PER = marcap 318,000,000,000원 / net_income 26,500,000천원=26,500,000,000원 = 12
  -> default_balanced screen PASSES (rank 1); ROE (0.0799 < 0.1) scores 0,
     while f_score/debt_ratio/PER/FCF pass -> total 0.25+0.2+0.15+0.15.
- Bank fixture corp (dart_fnltt_e2e_bank_11011.json, industry_code 64111):
    debt_ratio is not_applicable (financial sector), and the corporation is
    excluded from the default universe with a recorded reason.

fnlttSinglAcntAll responses carry no rcept_dt, so after ingestion the test
sets filing.accepted_at to the fixture receipt date (2026-03-31) - the value
list.json discovery would have supplied - to make the filings visible to the
point-in-time compute snapshot.

Real-API smoke (``-m real``, requires MYSTOCK_REAL=1 and DART_API_KEY in .env;
deselected by default via pyproject addopts): real DART ingestion of 3
companies for one year + one real KRX trading day. OFS-only selection rule
(deterministic): from that day's KRX-sourced l1b_price_daily marcap, KOSDAQ
common shares by market cap ascending (stock_code tiebreak); the FIRST
candidate whose CFS request returns vendor status 013 (i.e. ingest falls back
to OFS) is adopted; corp_class='K' is then verified via company.json. Raw
responses are copied into tests/fixtures/real/ and scanned for the API key.
"""

from __future__ import annotations

import gzip
import json
import os
import sqlite3
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from mystock.compute.context import SnapshotSpec
from mystock.compute.engine import recompute_indicators
from mystock.config import Settings
from mystock.db.ingestion.dart import DartClient, RawFileStore, ingest_dart_report
from mystock.db.storage.database import connect
from mystock.db.storage.schema import apply_schema
from mystock.screening.scorecards import DEFAULT_BALANCED
from mystock.screening.service import run_screen
from mystock.screening.universe import classify_preferred

FIXTURES = Path(__file__).parents[1] / "fixtures" / "dart"
REAL_FIXTURES = Path(__file__).parents[1] / "fixtures" / "real"
SAMSUNG_FIXTURE = FIXTURES / "dart_fnltt_e2e_samsung_like_11011.json"
BANK_FIXTURE = FIXTURES / "dart_fnltt_e2e_bank_11011.json"

API_KEY = "e2e-test-key-not-real"
SAMSUNG_CORP = "00126380"
BANK_CORP = "00987654"
RECEIPT_DATE = "2026-03-31"  # fixture 사업보고서 접수일 (list.json would supply rcept_dt)
# Relative to real time (not a fixed calendar date): accepted_at/RECEIPT_DATE
# and TRADE_DATE below are fixed past dates, always < AS_OF. INGESTED_THROUGH
# gives ingest_dart_report's real wall-clock created_at a full day of slack
# past AS_OF, so the look-ahead guard (created_at <= ingested_through) never
# flakes out from the suite happening to run right at a UTC day boundary.
AS_OF = datetime.now(UTC)
INGESTED_THROUGH = AS_OF + timedelta(days=1)
TRADE_DATE = "2026-07-30"

# Hand-calculated expectations (amounts in the fixture are 천원; ratios unitless).
ROE_EXPECTED = Decimal(26_500_000) / Decimal(331_800_000)
DEBT_RATIO_EXPECTED = Decimal(98_700_000) / Decimal(344_900_000)
CURRENT_RATIO_EXPECTED = Decimal("2.5")
PER_EXPECTED = Decimal(318_000_000_000) / Decimal(26_500_000_000)


def _settings(tmp_path: Path) -> Settings:
    return Settings(dart_api_key=SecretStr(API_KEY), data_root=tmp_path / "data")


def _seed_corporation(
    conn: sqlite3.Connection,
    corp_code: str,
    name: str,
    stock_code: str,
    industry_code: str,
    *,
    market_cap: str,
) -> int:
    """Corporation + non-financial/financial profile + KOSPI common share + quote."""
    cursor = conn.execute(
        "INSERT INTO l1b_corporation (corp_code, corp_name, created_at) VALUES (?, ?, ?)",
        (corp_code, name, "2026-07-30T00:00:00.000Z"),
    )
    corp_id = int(cursor.lastrowid)
    conn.execute(
        "INSERT INTO l1b_corporation_profile (corporation_id, corp_class, industry_code,"
        " fiscal_month, updated_at) VALUES (?, 'Y', ?, 12, ?)",
        (corp_id, industry_code, "2026-07-30T00:00:00.000Z"),
    )
    sec_cursor = conn.execute(
        "INSERT INTO l1b_security (corporation_id, stock_code, security_name, market,"
        " created_at) VALUES (?, ?, ?, 'KOSPI', ?)",
        (corp_id, stock_code, name, "2026-07-30T00:00:00.000Z"),
    )
    conn.execute(
        "INSERT INTO l1b_price_daily (security_id, trade_date, open_text, high_text,"
        " low_text, close_text, volume_text, amount_text, marcap_text,"
        " listed_shares_text, source, first_ingested_at)"
        " VALUES (?, ?, NULL, NULL, NULL, '53000', NULL, NULL, ?, '6000000',"
        " 'krx', ?)",
        (int(sec_cursor.lastrowid), TRADE_DATE, market_cap, "2026-07-30T00:00:00.000Z"),
    )
    return corp_id


class _FinancialRouter:
    """Serve fixture payloads keyed by (corp_code, fs_div)."""

    def __init__(self, payloads: dict[tuple[str, str], bytes]) -> None:
        self.payloads = payloads

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/fnlttSinglAcntAll.json"
        key = (request.url.params["corp_code"], request.url.params["fs_div"])
        assert key in self.payloads, f"unexpected request {key}"
        return httpx.Response(200, content=self.payloads[key])


@pytest.fixture
def e2e_db(tmp_path: Path):
    """Ingest both fixture corps into a tmp DB; yield (conn, settings, corp ids)."""
    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    apply_schema(conn)
    samsung_id = _seed_corporation(
        conn, SAMSUNG_CORP, "삼성유사전자", "005930", "26111", market_cap="318000000000"
    )
    bank_id = _seed_corporation(
        conn, BANK_CORP, "테스트금융지주", "055550", "64111", market_cap="90000000000"
    )
    conn.commit()
    router = _FinancialRouter(
        {
            (SAMSUNG_CORP, "CFS"): SAMSUNG_FIXTURE.read_bytes(),
            (BANK_CORP, "CFS"): BANK_FIXTURE.read_bytes(),
        }
    )
    client = DartClient(API_KEY, transport=httpx.MockTransport(router), sleep=lambda _s: None)
    try:
        for corp_code in (SAMSUNG_CORP, BANK_CORP):
            result = ingest_dart_report(
                conn,
                client,
                RawFileStore(conn),
                settings,
                corp_code=corp_code,
                bsns_year="2025",
                reprt_code="11011",
                today=date(2026, 7, 30),
            )
            assert result.outcome == "data"
            assert result.scope == "CFS"
            assert result.errors == ()
        # fnlttSinglAcntAll carries no rcept_dt; simulate discovery's accepted_at.
        conn.execute("UPDATE l1b_filing SET accepted_at = ?", (RECEIPT_DATE,))
        conn.commit()
        yield conn, samsung_id, bank_id
    finally:
        client.close()
        conn.close()


def _compute(conn: sqlite3.Connection) -> int:
    run_id = recompute_indicators(
        conn, SnapshotSpec(available_as_of=AS_OF, ingested_through=INGESTED_THROUGH)
    )
    status = conn.execute(
        "SELECT status FROM l2_compute_run WHERE id = ?", (int(run_id),)
    ).fetchone()
    assert status[0] == "complete"
    return int(run_id)


def _indicator(conn: sqlite3.Connection, run_id: int, corp_id: int, code: str):
    return conn.execute(
        "SELECT value_text, status, reason_code FROM l2_indicator_value"
        " WHERE compute_run_id = ? AND subject_kind = 'corporation' AND subject_id = ?"
        " AND indicator_code = ?",
        (run_id, corp_id, code),
    ).fetchone()


def test_e2e_samsung_like_hand_calculated_indicators(e2e_db) -> None:
    conn, samsung_id, _bank_id = e2e_db
    run_id = _compute(conn)

    value_text, status, _ = _indicator(conn, run_id, samsung_id, "return_on_equity")
    assert status == "ok"
    assert Decimal(value_text) == ROE_EXPECTED

    value_text, status, _ = _indicator(conn, run_id, samsung_id, "debt_to_equity_ratio")
    assert status == "ok"
    assert Decimal(value_text) == DEBT_RATIO_EXPECTED

    value_text, status, _ = _indicator(conn, run_id, samsung_id, "current_ratio")
    assert status == "ok"
    assert Decimal(value_text) == CURRENT_RATIO_EXPECTED

    # PER is a security-subject valuation indicator: marcap 3180억 / NI 265억 = 12.
    row = conn.execute(
        "SELECT value_text, status FROM l2_indicator_value"
        " WHERE compute_run_id = ? AND subject_kind = 'security'"
        " AND indicator_code = 'price_to_earnings_ratio'",
        (run_id,),
    ).fetchone()
    assert row[1] == "ok"
    assert Decimal(row[0]) == PER_EXPECTED


def test_e2e_bank_debt_ratio_not_applicable(e2e_db) -> None:
    conn, _samsung_id, bank_id = e2e_db
    run_id = _compute(conn)

    value_text, status, reason_code = _indicator(conn, run_id, bank_id, "debt_to_equity_ratio")
    assert status == "not_applicable"
    assert reason_code == "not_applicable_sector"
    assert value_text is None

    # The bank still gets applicable indicators computed (ROE: 4.5M / 50M avg).
    value_text, status, _ = _indicator(conn, run_id, bank_id, "return_on_equity")
    assert status == "ok"
    assert Decimal(value_text) == Decimal(4_500_000) / Decimal(50_000_000)


def test_e2e_screen_full_cycle(e2e_db) -> None:
    conn, samsung_id, bank_id = e2e_db
    run_id = _compute(conn)

    screen_run_id = run_screen(conn, DEFAULT_BALANCED, compute_run_id=run_id)
    rows = {
        row[0]: row[1:]
        for row in conn.execute(
            "SELECT corporation_id, passed, rank, score_text, details_json"
            " FROM l2_screen_result WHERE screen_run_id = ?",
            (screen_run_id,),
        ).fetchall()
    }

    passed, rank, score_text, details = rows[samsung_id]
    assert passed == 1
    assert rank == 1
    # F-score (6) 0.25 + debt_ratio 0.2 + PER 0.15 + FCF 0.15; ROE contributes 0.
    assert Decimal(score_text) == Decimal("0.75")
    term_outcomes = {t["indicator"]: t["outcome"] for t in json.loads(details)["terms"]}
    assert term_outcomes["return_on_equity"] == "fail"  # 0.0799 < 0.1
    assert term_outcomes["piotroski_f_score"] == "pass"
    assert term_outcomes["debt_to_equity_ratio"] == "pass"
    assert term_outcomes["price_to_earnings_ratio"] == "pass"
    assert term_outcomes["free_cash_flow"] == "pass"

    passed, rank, score_text, details = rows[bank_id]
    assert passed == 0
    assert rank is None
    reasons = json.loads(details)["universe_exclusion"]["reasons"]
    assert any(r["reason"] == "financial_sector" for r in reasons)


# ---------------------------------------------------------------- real smoke

REAL_ENV = "MYSTOCK_REAL"
requires_real = pytest.mark.skipif(
    os.environ.get(REAL_ENV) != "1", reason=f"real API smoke requires {REAL_ENV}=1"
)

SMOKE_YEAR = "2024"  # FY2024 사업보고서: filed by every listed corp, deterministic
SMOKE_TARGETS = (("005930", "삼성전자", "samsung"), ("055550", "신한지주", "shinhan"))
OFS_CANDIDATE_LIMIT = 10


def _load_raw_bytes(conn: sqlite3.Connection, raw_file_id: int) -> tuple[bytes, str]:
    file_path, codec, vendor_status = conn.execute(
        "SELECT file_path, storage_codec, vendor_status FROM l1a_raw_file WHERE id = ?",
        (raw_file_id,),
    ).fetchone()
    blob = Path(file_path).read_bytes()
    return (gzip.decompress(blob) if codec == "gzip" else blob), vendor_status


@pytest.mark.real
@requires_real
def test_smoke_real_dart_and_krx(tmp_path: Path) -> None:
    """Real DART: 3 corps x 1 year + real KRX day; refresh raw fixtures."""
    from mystock.db.ingestion.dart import ingest_company_profiles, ingest_corplist
    from mystock.db.ingestion.krx import (
        KrxOpenApiClient,
        krx_file_path,
        normalize_krx_bydd,
        persist_krx_fetch,
    )

    settings = Settings(data_root=tmp_path / "data")
    api_key = settings.dart_api_key.get_secret_value()
    conn = connect(settings.db_path)
    apply_schema(conn)
    client = DartClient.from_settings(settings)
    store = RawFileStore(conn)
    saved: list[Path] = []
    try:
        corplist = ingest_corplist(conn, client, store, settings)
        print(f"\ncorplist: {corplist.corporations_upserted} corporations")

        # One real KRX day (KOSPI+KOSDAQ) for price_daily marcap.
        today = date.today()
        if settings.krx_api_key is None:
            pytest.skip("KRX_API_KEY not set")
        with KrxOpenApiClient(settings.krx_api_key.get_secret_value()) as krx:
            for market in ("KOSPI", "KOSDAQ"):
                fetch = krx.fetch_bydd(market, today)
                raw_id = persist_krx_fetch(
                    conn,
                    fetch,
                    file_path=krx_file_path(
                        settings.l1_market_krx_openapi_dir, market, today
                    ),
                )
                if fetch.rows:
                    normalize_krx_bydd(conn, raw_id, today, fetch.rows)
        price_n = conn.execute("SELECT COUNT(*) FROM l1b_price_daily").fetchone()[0]
        print(f"KRX day {today}: {price_n} price_daily rows")

        def corp_code_for(stock_code: str) -> str:
            row = conn.execute(
                "SELECT c.corp_code FROM l1b_corporation c"
                " JOIN l1b_security s ON s.corporation_id = c.id WHERE s.stock_code = ?",
                (stock_code,),
            ).fetchone()
            assert row is not None, f"stock {stock_code} not in corplist"
            return str(row[0])

        def ingest_and_report(stock_code: str, label: str):
            corp_code = corp_code_for(stock_code)
            result = ingest_dart_report(
                conn, client, store, settings,
                corp_code=corp_code, bsns_year=SMOKE_YEAR, reprt_code="11011",
            )
            print(
                f"{label} ({stock_code}, corp_code={corp_code}): outcome={result.outcome}"
                f" scope={result.scope} account_values={result.account_values}"
                f" report_periods={result.report_periods}"
            )
            return corp_code, result

        # (a) CFS-holding large cap + (b) financial holding company.
        ingested = {}
        for stock_code, name, slug in SMOKE_TARGETS:
            _, result = ingest_and_report(stock_code, name)
            assert result.outcome == "data"
            assert result.scope == "CFS"
            assert result.account_values > 0
            ingested[stock_code] = (slug, result)

        # (c) OFS-only: KOSDAQ common shares by marcap ascending from price_daily.
        rows = conn.execute(
            "SELECT pd.marcap_text, s.stock_code, s.security_name"
            " FROM l1b_price_daily pd"
            " JOIN l1b_security s ON s.id = pd.security_id"
            " WHERE pd.trade_date = ? AND s.market = 'KOSDAQ'"
            " AND pd.marcap_text IS NOT NULL"
            " ORDER BY CAST(pd.marcap_text AS INTEGER), s.stock_code",
            (today.isoformat(),),
        ).fetchall()
        candidates = []
        for marcap_text, code, name in rows:
            if classify_preferred(name, None, code) is not None:
                continue
            candidates.append((int(marcap_text), code, name))

        rationale: list[str] = []
        ofs_pick = None
        for marcap, code, name in candidates[:OFS_CANDIDATE_LIMIT]:
            corp_code = corp_code_for(code)
            ingest_company_profiles(conn, client, store, settings, corp_codes=[corp_code])
            profile = conn.execute(
                "SELECT corp_class FROM l1b_corporation_profile p"
                " JOIN l1b_corporation c ON c.id = p.corporation_id WHERE c.corp_code = ?",
                (corp_code,),
            ).fetchone()
            corp_class = profile[0] if profile is not None else None
            if corp_class != "K":
                rationale.append(
                    f"  skipped {code} {name} (marcap={marcap}): corp_class={corp_class}"
                )
                continue
            _, result = ingest_and_report(code, f"OFS-candidate {name}")
            rationale.append(
                f"  tried {code} {name} (marcap={marcap}, corp_class=K):"
                f" CFS scope={result.scope} outcome={result.outcome}"
            )
            if result.scope == "OFS":
                ofs_pick = (corp_code, code, name, marcap, result)
                break
        print("OFS-only selection rationale (marcap ascending, first CFS status 013):")
        print("\n".join(rationale))
        assert ofs_pick is not None, (
            f"no OFS-only corp among the {OFS_CANDIDATE_LIMIT} smallest KOSDAQ caps"
        )
        ofs_corp_code, ofs_code, ofs_name, ofs_marcap, ofs_result = ofs_pick
        assert ofs_result.account_values > 0
        print(
            f"SELECTED OFS-only: {ofs_code} {ofs_name} (corp_code={ofs_corp_code},"
            f" marcap={ofs_marcap})"
        )

        # Every financial probe above was gated on corp_class='K'.
        print("selected corp corp_class=K (verified before CFS probe)")

        # Fixture refresh: copy the three corps' financial raws into fixtures/real.
        ingested[ofs_code] = (f"ofs_{ofs_code}", ofs_result)
        for stock_code, (name, result) in ingested.items():
            assert result.raw_file_ids
            body, vendor_status = _load_raw_bytes(conn, result.raw_file_ids[-1])
            assert vendor_status == "000"
            dest = REAL_FIXTURES / f"dart_fnltt_real_{name}_{SMOKE_YEAR}_{result.scope}.json"
            dest.write_bytes(body)
            saved.append(dest)
            print(f"saved fixture {dest.name} ({len(body)} bytes, stock={stock_code})")
    finally:
        client.close()
        conn.close()

    # The API key must not appear in ANY saved fixture file.
    for path in REAL_FIXTURES.iterdir():
        if path.is_file():
            assert api_key.encode() not in path.read_bytes(), f"API key leaked into {path}"
    assert len(saved) == 4
