"""Integration coverage for the compute engine (plan todo 13).

Fixture DB is built with direct SQL inserts (no ingestion round-trip): one
corporation with two annual filings (FY2024 + FY2025, CFS, standard IFRS
account ids), one linked security with market observations, plus a second
corporation with a filing but NO profile/security (malformed-input probe).

Scenarios:
- happy path: run publishes complete + expected indicator rows/values
- rerun over identical L1 state -> NEW l2_compute_run, same input_fingerprint
- exception injected mid-compute -> run failed, ZERO l2_indicator_value rows
- point-in-time: an amendment accepted AFTER available_as_of is invisible;
  the same amendment accepted before as_of replaces the original (stale-state
  probe in both directions)
"""

import json
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from mystock.compute.account_mapping import ACCOUNT_MAP_VERSION
from mystock.compute.catalog import FORMULA_SET_VERSION
from mystock.compute.context import SnapshotSpec
from mystock.compute.engine import recompute_indicators
from mystock.db.storage.database import connect
from mystock.db.storage.schema import apply_schema
from tests.integration.conftest import (
    AS_OF,
    FUNDAMENTAL_COUNT,
    NOW,
    VALUATION_COUNT,
    _seed,
    _snapshot,
)

# Hand-computed expectations for the fixture below (all amounts unit_multiplier=1):
# FY2025: net_income 180, equity avg (1000+1200)/2=1100 -> roe = 180/1100
ROE_2025 = Decimal(180) / Decimal(1100)
# FY2025 current assets 1000 / current liabilities 500
CURRENT_RATIO_2025 = Decimal(1000) / Decimal(500)
# revenue yoy: (1200-1000)/1000
REVENUE_YOY = Decimal("0.2")
# marcap 3600 / net_income 180 = 20
PER = Decimal(20)


@pytest.fixture
def db_conn(tmp_path: Path):
    conn = connect(tmp_path / "db" / "mystock.db")
    apply_schema(conn)
    yield conn
    conn.close()


def _values(conn: sqlite3.Connection, run_id: int) -> dict[tuple[str, int, str], tuple]:
    rows = conn.execute(
        "SELECT subject_kind, subject_id, indicator_code, value_text, status,"
        " reason_code, input_refs_json FROM l2_indicator_value WHERE compute_run_id = ?",
        (run_id,),
    ).fetchall()
    return {(r[0], r[1], r[2]): (r[3], r[4], r[5], r[6]) for r in rows}


def test_run_publishes_expected_indicators(db_conn: sqlite3.Connection) -> None:
    ids = _seed(db_conn)

    run_id = recompute_indicators(db_conn, _snapshot(), now=lambda: NOW)

    run = db_conn.execute(
        "SELECT status, formula_set_version, account_map_version,"
        " selection_policy_json, input_fingerprint, detail_json FROM l2_compute_run"
        " WHERE id = ?",
        (run_id,),
    ).fetchone()
    assert run[0] == "complete"
    assert run[1] == FORMULA_SET_VERSION
    assert run[2] == ACCOUNT_MAP_VERSION
    policy = json.loads(run[3])
    assert policy["scope_order"] == ["CFS", "OFS"]
    assert policy["restatement_policy"] == "latest_available"
    assert len(run[4]) == 64 and run[4] != "0" * 64

    values = _values(db_conn, run_id)
    corp1, corp2, security = ids["corp1"], ids["corp2"], ids["security"]
    # corp1: full fundamentals + valuation per linked security.
    corp1_fundamentals = {
        code: v for (kind, sid, code), v in values.items() if kind == "corporation" and sid == corp1
    }
    assert len(corp1_fundamentals) == FUNDAMENTAL_COUNT
    corp1_security = {
        code: v for (kind, sid, code), v in values.items() if kind == "security" and sid == security
    }
    assert len(corp1_security) == VALUATION_COUNT

    assert corp1_fundamentals["return_on_equity"][0] == str(ROE_2025)
    assert corp1_fundamentals["return_on_equity"][1] == "ok"
    assert corp1_fundamentals["current_ratio"][0] == str(CURRENT_RATIO_2025)
    assert corp1_fundamentals["revenue_year_over_year_growth"][0] == str(REVENUE_YOY)
    assert corp1_security["price_to_earnings_ratio"][0] == str(PER)
    # cagr needs a 2022 flow the fixture lacks -> explicit missing, never a guess.
    assert corp1_fundamentals["revenue_compound_annual_growth_rate_3year"][1] == "missing"
    assert corp1_fundamentals["revenue_compound_annual_growth_rate_3year"][2] == (
        "missing_prior_period"
    )
    # f_score is ok over two full years and lands in [0, 8].
    assert corp1_fundamentals["piotroski_f_score"][1] == "ok"
    assert Decimal(0) <= Decimal(corp1_fundamentals["piotroski_f_score"][0]) <= Decimal(8)
    # provenance: ok values reference selected L1 l1b_account_value ids.
    roe_refs = json.loads(corp1_fundamentals["return_on_equity"][3])
    assert roe_refs["account_value_ids"], "roe must carry L1 provenance"
    per_refs = json.loads(corp1_security["price_to_earnings_ratio"][3])
    assert per_refs["price_daily_rowids"], "per must reference the price_daily row"

    # corp2 (no profile/security): fundamentals only, industry None -> non-financial,
    # no security-kind rows, run still complete.
    corp2_rows = {k[2]: v for k, v in values.items() if k[0] == "corporation" and k[1] == corp2}
    assert len(corp2_rows) == FUNDAMENTAL_COUNT
    assert corp2_rows["operating_profit_margin"][1] == "missing"  # no operating_income fact
    assert not any(k[0] == "security" and k[1] != security for k in values)


def test_millisecond_ingestion_time_is_visible_before_microsecond_cutoff(
    db_conn: sqlite3.Connection,
) -> None:
    ids = _seed(db_conn)
    db_conn.execute(
        "UPDATE l1b_filing SET created_at = '2026-07-30T12:00:00.123Z'"
    )
    db_conn.execute(
        "UPDATE l1b_price_daily SET first_ingested_at = '2026-07-30T12:00:00.123Z'"
    )
    db_conn.commit()
    snapshot = SnapshotSpec(
        available_as_of=AS_OF,
        ingested_through=datetime(2026, 7, 30, 12, 0, 0, 123500, tzinfo=UTC),
    )

    run_id = recompute_indicators(db_conn, snapshot, now=lambda: NOW)

    values = _values(db_conn, run_id)
    assert values[("corporation", ids["corp1"], "return_on_equity")][1] == "ok"
    assert values[("security", ids["security"], "price_to_earnings_ratio")][1] == "ok"


def test_rerun_publishes_new_run_with_same_fingerprint(db_conn: sqlite3.Connection) -> None:
    _seed(db_conn)

    first = recompute_indicators(db_conn, _snapshot(), now=lambda: NOW)
    second = recompute_indicators(db_conn, _snapshot(), now=lambda: NOW)

    assert first != second
    rows = db_conn.execute(
        "SELECT input_fingerprint, status FROM l2_compute_run ORDER BY id"
    ).fetchall()
    assert len(rows) == 2
    assert rows[0][0] == rows[1][0]
    assert [r[1] for r in rows] == ["complete", "complete"]
    assert _values(db_conn, first).keys() != set()  # first run's rows untouched
    assert len(_values(db_conn, second)) == len(_values(db_conn, first))


def test_exception_mid_compute_fails_run_with_zero_values(
    db_conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(db_conn)

    def boom(context, definitions):  # noqa: ANN001, ANN202 - test double
        raise RuntimeError("injected mid-compute failure")

    monkeypatch.setattr("mystock.compute.engine.compute_company_indicators", boom)

    run_id = recompute_indicators(db_conn, _snapshot(), now=lambda: NOW)

    status, detail = db_conn.execute(
        "SELECT status, detail_json FROM l2_compute_run WHERE id = ?", (run_id,)
    ).fetchone()
    assert status == "failed"
    assert "injected mid-compute failure" in detail
    assert (
        db_conn.execute(
            "SELECT COUNT(*) FROM l2_indicator_value WHERE compute_run_id = ?", (run_id,)
        ).fetchone()[0]
        == 0
    )


def test_amendment_after_as_of_is_invisible(db_conn: sqlite3.Connection) -> None:
    _seed(db_conn, amended=True)

    run_id = recompute_indicators(db_conn, _snapshot(), now=lambda: NOW)

    values = _values(db_conn, run_id)
    corp1_values = {
        code: v for (kind, sid, code), v in values.items() if kind == "corporation" and sid == 1
    }
    # Original FY2025 filing still governs: roe uses net_income 180, not 999.
    assert corp1_values["return_on_equity"][0] == str(ROE_2025)
    assert corp1_values["net_profit_margin"][0] == str(Decimal(180) / Decimal(1200))
    # Fingerprint matches the un-amended selection (amendment never enters it).
    fingerprint = db_conn.execute(
        "SELECT input_fingerprint FROM l2_compute_run WHERE id = ?", (run_id,)
    ).fetchone()[0]
    clean_path = Path(db_conn.execute("PRAGMA database_list").fetchone()[2]).parent / "clean.db"
    clean = connect(clean_path)
    apply_schema(clean)
    _seed(clean, amended=False)
    clean_run = recompute_indicators(clean, _snapshot(), now=lambda: NOW)
    clean_fingerprint = clean.execute(
        "SELECT input_fingerprint FROM l2_compute_run WHERE id = ?", (clean_run,)
    ).fetchone()[0]
    clean.close()
    assert fingerprint == clean_fingerprint


def test_amendment_before_as_of_replaces_original(db_conn: sqlite3.Connection) -> None:
    _seed(db_conn, amended=True)
    later = datetime(2026, 8, 2, tzinfo=UTC)

    run_id = recompute_indicators(
        db_conn, _snapshot(as_of=later), now=lambda: NOW
    )

    values = _values(db_conn, run_id)
    corp1_values = {
        code: v for (kind, sid, code), v in values.items() if kind == "corporation" and sid == 1
    }
    # Restated net_income 999 flows through: net_margin = 999/1200.
    assert corp1_values["net_profit_margin"][0] == str(Decimal(999) / Decimal(1200))
    assert corp1_values["return_on_equity"][0] != str(ROE_2025)
