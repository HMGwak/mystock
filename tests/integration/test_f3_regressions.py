"""Regression coverage for the F3 findings (see .omo/evidence/f3-dart-screener.md).

F1: the ``ingest dart --corp`` path (_commit_batch) never persisted
filing.accepted_at, so every --corp-ingested filing was invisible to
select_filings and compute silently published zero indicator rows.
F2: interim reports stored their quarter-end balance-sheet instants under
the bare fiscal-year label, collapsing Q1/half/Q3/annual instants onto one
resolved period_end -> conflicting_values on every balance-sheet ratio.
Guard: a run that computes zero ok-status values across all subjects is a
loud failure, never a silent complete.
"""

import json
import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from mystock.config import Settings
from mystock.indicators.models import SnapshotSpec
from mystock.indicators.service import recompute_indicators
from mystock.ingestion.dart import DartClient, RawFileStore
from mystock.ingestion.service import ingest_dart_report
from mystock.storage.database import connect
from mystock.storage.migrations import migrate

API_KEY = "integration-test-key-not-real"
CORP_CODE = "00126380"
FIXED_DAY = date(2027, 7, 30)
ANNUAL_PATH = (
    Path(__file__).parents[1] / "fixtures" / "raw" / "dart_fnltt_e2e_samsung_like_11011.json"
)

# One (reprt_code, rcept_no, balance-sheet scale) per report slot of FY2025.
# The interim scales make each report's current instant DIFFER from the annual
# one: if interim instants ever collapse onto the fiscal year end again, the
# formula layer must report conflicting_values and this test fails.
REPORT_SLOTS: tuple[tuple[str, str, Decimal], ...] = (
    ("11013", "20260515000001", Decimal("0.90")),
    ("11012", "20260814000001", Decimal("0.93")),
    ("11014", "20261114000001", Decimal("0.96")),
    ("11011", "20270331000001", Decimal("1.00")),
)
EXPECTED_QUARTER_LABEL = {"11013": "2025-Q1", "11012": "2025-Q2", "11014": "2025-Q3"}


def _settings(tmp_path: Path) -> Settings:
    data_root = tmp_path / "data"
    raw_root = data_root / "l1_raw"
    return Settings(
        dart_api_key=SecretStr(API_KEY),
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


def _report_payload(reprt_code: str, rcept_no: str, bs_scale: Decimal) -> bytes:
    """Derive one report slot's payload from the annual samsung-like fixture.

    Rows keep their structure; only the identity fields change plus, for
    interim slots, the current (thstrm) balance-sheet amounts are scaled so
    each report claims a genuinely different quarter-end balance.
    """
    rows = json.loads(ANNUAL_PATH.read_bytes())["list"]
    payload_rows = []
    for row in rows:
        updated = dict(row)
        updated["reprt_code"] = reprt_code
        updated["rcept_no"] = rcept_no
        if row["sj_div"] == "BS" and bs_scale != 1:
            raw = row.get("thstrm_amount")
            if isinstance(raw, str) and raw.strip():
                scaled = int(Decimal(raw.replace(",", "")) * bs_scale)
                updated["thstrm_amount"] = f"{scaled:,}"
        payload_rows.append(updated)
    return json.dumps({"status": "000", "list": payload_rows}, ensure_ascii=False).encode()


class ReportRouter:
    """Answer fnlttSinglAcntAll with the payload for the requested reprt_code."""

    def __init__(self, payloads: dict[str, bytes]) -> None:
        self.payloads = payloads

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/fnlttSinglAcntAll.json"
        return httpx.Response(200, content=self.payloads[request.url.params["reprt_code"]])


@pytest.fixture
def db_conn(tmp_path: Path):
    conn = connect(tmp_path / "db" / "mystock.db")
    migrate(conn)
    conn.execute(
        "INSERT INTO l1b_corporation (corp_code, corp_name, created_at) VALUES (?, ?, ?)",
        (CORP_CODE, "테스트기업", "2026-07-30T00:00:00.000Z"),
    )
    conn.commit()
    yield conn
    conn.close()


def _ingest_slot(
    conn: sqlite3.Connection,
    tmp_path: Path,
    reprt_code: str,
    payload: bytes,
    *,
    bsns_year: str = "2025",
) -> None:
    client = DartClient(
        API_KEY,
        transport=httpx.MockTransport(ReportRouter({reprt_code: payload})),
        sleep=lambda _seconds: None,
    )
    try:
        result = ingest_dart_report(
            conn,
            client,
            RawFileStore(conn),
            _settings(tmp_path),
            corp_code=CORP_CODE,
            bsns_year=bsns_year,
            reprt_code=reprt_code,
            today=FIXED_DAY,
        )
    finally:
        client.close()
    assert result.outcome == "data"


def test_ingest_persists_accepted_at(db_conn: sqlite3.Connection, tmp_path: Path) -> None:
    """F1: the --corp ingest path must store the filing's acceptance date."""
    _ingest_slot(db_conn, tmp_path, "11011", _report_payload("11011", "20270331000001", Decimal(1)))

    row = db_conn.execute(
        "SELECT accepted_at FROM l1b_filing WHERE receipt_no = '20270331000001'"
    ).fetchone()
    assert row is not None
    assert row[0] == "20270331"  # rcept_no date prefix, matching the discovery path


def test_multi_report_year_balance_sheet_ratios_ok(
    db_conn: sqlite3.Connection, tmp_path: Path
) -> None:
    """F2: 1Q + half-year + 3Q + annual of one year must not conflict."""
    for reprt_code, rcept_no, scale in REPORT_SLOTS:
        _ingest_slot(db_conn, tmp_path, reprt_code, _report_payload(reprt_code, rcept_no, scale))

    # The interim instants are stored under quarter labels, never collapsed
    # onto the fiscal year end.
    labels = {
        row[0]: row[1]
        for row in db_conn.execute(
            "SELECT f.report_code, rp.period_end FROM l1b_report_period rp"
            " JOIN l1b_filing f ON f.id = rp.filing_id"
            " WHERE rp.statement_kind = 'BS' AND rp.source_column = 'thstrm_amount'"
        ).fetchall()
    }
    for reprt_code, label in EXPECTED_QUARTER_LABEL.items():
        assert labels[reprt_code] == label
    assert labels["11011"] == "2025"

    snapshot = SnapshotSpec(
        available_as_of=datetime(2027, 7, 1, tzinfo=UTC),
        ingested_through=datetime.now(UTC),
    )
    run_id = recompute_indicators(db_conn, snapshot)

    run = db_conn.execute("SELECT status FROM l2_compute_run WHERE id = ?", (run_id,)).fetchone()
    assert run[0] == "complete"
    conflicts = db_conn.execute(
        "SELECT COUNT(*) FROM l2_indicator_value WHERE reason_code = 'conflicting_values'"
    ).fetchone()[0]
    assert conflicts == 0
    ratios = {
        row[0]: (row[1], row[2])
        for row in db_conn.execute(
            "SELECT indicator_code, status, value_text FROM l2_indicator_value"
            " WHERE indicator_code IN ('debt_to_equity_ratio', 'current_ratio',"
            " 'return_on_equity', 'asset_turnover_ratio')"
        ).fetchall()
    }
    assert set(ratios) == {
        "debt_to_equity_ratio",
        "current_ratio",
        "return_on_equity",
        "asset_turnover_ratio",
    }
    for code, (status, _value_text) in ratios.items():
        assert status == "ok", f"{code}: {status}"
    # The annual report's year-end instant is the current balance (scale 1.00).
    assert Decimal(ratios["current_ratio"][1]) == Decimal("250000000") / Decimal("100000000")


def test_zero_ok_run_is_a_loud_failure(db_conn: sqlite3.Connection) -> None:
    """Guard: eligible facts but zero ok values -> failed run, not complete."""
    corp_id = db_conn.execute(
        "SELECT id FROM l1b_corporation WHERE corp_code = ?", (CORP_CODE,)
    ).fetchone()[0]
    filing_id = db_conn.execute(
        "INSERT INTO l1b_filing (corporation_id, receipt_no, business_year, report_code,"
        " statement_scope, accepted_at, created_at)"
        " VALUES (?, '20260302000099', '2025', '11011', 'CFS', '20260302',"
        " '2026-03-02T00:00:00.000Z')",
        (corp_id,),
    ).lastrowid
    period_id = db_conn.execute(
        "INSERT INTO l1b_report_period (filing_id, statement_kind, source_column,"
        " period_role, value_semantics, period_start, period_end, duration_days)"
        " VALUES (?, 'BS', 'thstrm_amount', 'current', 'instant', NULL, '2025', NULL)",
        (filing_id,),
    ).lastrowid
    # Inventory alone feeds no ratio: every definition must report missing.
    db_conn.execute(
        "INSERT INTO l1b_account_value (report_period_id, row_ordinal, statement_scope,"
        " source_account_id, account_name, amount_text, currency, unit_multiplier)"
        " VALUES (?, 1, 'CFS', 'ifrs-full_Inventories', '재고자산', '1000', 'KRW', 1)",
        (period_id,),
    )
    db_conn.commit()

    snapshot = SnapshotSpec(
        available_as_of=datetime(2026, 7, 1, tzinfo=UTC),
        ingested_through=datetime(2026, 7, 30, tzinfo=UTC),
    )
    run_id = recompute_indicators(db_conn, snapshot)

    status, detail = db_conn.execute(
        "SELECT status, detail_json FROM l2_compute_run WHERE id = ?", (run_id,)
    ).fetchone()
    assert status == "failed"
    assert "zero_ok_values" in detail
    rows = db_conn.execute(
        "SELECT COUNT(*) FROM l2_indicator_value WHERE compute_run_id = ?", (run_id,)
    ).fetchone()[0]
    assert rows == 0
