"""L2a/L2b layer split coverage (compute --layer).

L2a ("statements"): indicators derived PURELY from parsed financial
statements - published per corporation. L2b ("market"): market-data-coupled
indicators (the 4 price_to_* valuation ratios) - published per security.
`compute --layer statements` must publish ZERO security-subject rows;
`--layer market` publishes only the 4 valuation codes; `all` is unchanged.

Screen on a statements-layer run is the intended mode for now: price_to_*
terms resolve as missing under the existing missing policy (never a crash).
"""

import json
import sqlite3
from pathlib import Path

import pytest

from mystock.indicators.service import (
    ALL_DEFINITIONS,
    MARKET_CODES,
    STATEMENT_CODES,
    VALUATION_CODES,
    recompute_indicators,
)
from mystock.indicators.terms import ValuationDefinition
from mystock.screening.scorecards import SCORECARDS
from mystock.screening.service import run_screen
from mystock.storage.database import connect
from mystock.storage.migrations import migrate
from tests.integration.test_compute_engine import (
    FUNDAMENTAL_COUNT,
    VALUATION_COUNT,
    _seed,
    _snapshot,
)

EXPECTED_MARKET_CODES = {
    "price_to_earnings_ratio",
    "price_to_book_ratio",
    "price_to_sales_ratio",
    "price_to_cash_flow_ratio",
}


@pytest.fixture
def seeded_conn(tmp_path: Path):
    conn = connect(tmp_path / "db" / "mystock.db")
    migrate(conn)
    ids = _seed(conn)
    yield conn, ids
    conn.close()


def _run_rows(conn: sqlite3.Connection, run_id: int) -> list[tuple]:
    return conn.execute(
        "SELECT subject_kind, indicator_code FROM l2_indicator_value"
        " WHERE compute_run_id = ?",
        (run_id,),
    ).fetchall()


def _policy(conn: sqlite3.Connection, run_id: int) -> dict:
    (text,) = conn.execute(
        "SELECT selection_policy_json FROM l2_compute_run WHERE id = ?", (run_id,)
    ).fetchone()
    return json.loads(text)


def _status(conn: sqlite3.Connection, run_id: int) -> str:
    (status,) = conn.execute(
        "SELECT status FROM l2_compute_run WHERE id = ?", (run_id,)
    ).fetchone()
    return status


def test_every_definition_carries_a_layer_tag() -> None:
    assert len(ALL_DEFINITIONS) > 0
    for definition in ALL_DEFINITIONS:
        assert definition.layer in ("statements", "market"), definition.code
    # L2b is exactly the market-data-coupled valuation set (the 4 price_to_*).
    market = {d.code for d in ALL_DEFINITIONS if d.layer == "market"}
    assert market == EXPECTED_MARKET_CODES == set(MARKET_CODES)
    assert market == {
        d.code for d in ALL_DEFINITIONS if isinstance(d, ValuationDefinition)
    }
    # Everything else (fundamentals, growth, cash, Piotroski) is L2a.
    assert STATEMENT_CODES == {d.code for d in ALL_DEFINITIONS} - MARKET_CODES
    assert VALUATION_CODES == MARKET_CODES
    assert len(ALL_DEFINITIONS) == len(STATEMENT_CODES) + len(MARKET_CODES)


def test_compute_layer_statements_publishes_corporation_rows_only(seeded_conn) -> None:
    conn, ids = seeded_conn
    run_id = recompute_indicators(conn, _snapshot(), layer="statements")
    assert _status(conn, int(run_id)) == "complete"
    rows = _run_rows(conn, int(run_id))
    assert rows, "statement-layer run must publish indicator rows"
    # ZERO security-subject rows; every row is corporation-subject, L2a code.
    assert {kind for kind, _ in rows} == {"corporation"}
    assert {code for _, code in rows} <= STATEMENT_CODES
    corporations = {row[0] for row in conn.execute("SELECT id FROM l1b_corporation")}
    assert len(rows) == FUNDAMENTAL_COUNT * len(corporations)
    assert ids["security"] is not None  # a linked security exists and is unused
    assert _policy(conn, int(run_id))["layer"] == "statements"


def test_compute_layer_market_publishes_only_the_four_valuations(seeded_conn) -> None:
    conn, ids = seeded_conn
    run_id = recompute_indicators(conn, _snapshot(), layer="market")
    assert _status(conn, int(run_id)) == "complete"
    rows = _run_rows(conn, int(run_id))
    assert {kind for kind, _ in rows} == {"security"}
    assert {code for _, code in rows} == EXPECTED_MARKET_CODES
    assert len(rows) == VALUATION_COUNT  # one linked security in the fixture
    assert all(code in MARKET_CODES for _, code in rows)
    assert _policy(conn, int(run_id))["layer"] == "market"


def test_compute_layer_all_records_all_and_matches_current_behavior(seeded_conn) -> None:
    conn, _ids = seeded_conn
    run_id = recompute_indicators(conn, _snapshot())
    assert _status(conn, int(run_id)) == "complete"
    rows = _run_rows(conn, int(run_id))
    assert {kind for kind, _ in rows} == {"corporation", "security"}
    assert _policy(conn, int(run_id))["layer"] == "all"


def test_screen_on_statements_run_reports_market_terms_missing(seeded_conn) -> None:
    conn, ids = seeded_conn
    run_id = recompute_indicators(conn, _snapshot(), layer="statements")
    screen_run_id = run_screen(
        conn, SCORECARDS["default_balanced"], compute_run_id=int(run_id)
    )
    rows = conn.execute(
        "SELECT corporation_id, details_json FROM l2_screen_result WHERE screen_run_id = ?",
        (screen_run_id,),
    ).fetchall()
    assert rows  # screened, no crash
    corp1_details = json.loads(
        next(details for corp_id, details in rows if corp_id == ids["corp1"])
    )
    term_status = {term["indicator"]: term["status"] for term in corp1_details["terms"]}
    # Market-coupled term is missing (L2b deferred), statement terms resolved.
    assert term_status["price_to_earnings_ratio"] == "missing"
    assert term_status["return_on_equity"] == "ok"
    assert term_status["free_cash_flow"] == "ok"
