"""L2a/L2b layer split coverage (compute --layer).

L2a: first-order indicators derived from L1b facts (financial statements AND
market observations). Fundamentals publish per corporation; valuation
(price_to_*) publish per security — subject kind is orthogonal to layer.

L2b: second-order / non-L1b indicators. Empty in v1; compute --layer l2b
publishes a complete run with zero indicator rows.

`compute --layer all` records layer=all and matches full-catalog behavior.
"""

import json
import sqlite3
from pathlib import Path

import pytest

from mystock.compute.definitions import ValuationDefinition
from mystock.compute.engine import (
    ALL_DEFINITIONS,
    L2A_CODES,
    L2B_CODES,
    VALUATION_CODES,
    recompute_indicators,
)
from mystock.db.storage.database import connect
from mystock.db.storage.schema import apply_schema
from mystock.screening.scorecards import SCORECARDS
from mystock.screening.service import run_screen
from tests.integration.test_compute_engine import (
    FUNDAMENTAL_COUNT,
    VALUATION_COUNT,
    _seed,
    _snapshot,
)

EXPECTED_VALUATION_CODES = {
    "price_to_earnings_ratio",
    "price_to_book_ratio",
    "price_to_sales_ratio",
    "price_to_cash_flow_ratio",
}


@pytest.fixture
def seeded_conn(tmp_path: Path):
    conn = connect(tmp_path / "db" / "mystock.db")
    apply_schema(conn)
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
        assert definition.layer in ("l2a", "l2b"), definition.code
    # v1: every definition is L2a (L1b-derived), including valuation.
    assert L2A_CODES == {d.code for d in ALL_DEFINITIONS}
    assert L2B_CODES == frozenset()
    assert VALUATION_CODES == EXPECTED_VALUATION_CODES
    assert VALUATION_CODES == {
        d.code for d in ALL_DEFINITIONS if isinstance(d, ValuationDefinition)
    }
    assert VALUATION_CODES <= L2A_CODES
    assert len(ALL_DEFINITIONS) == len(L2A_CODES) + len(L2B_CODES)


def test_compute_layer_l2a_publishes_fundamentals_and_valuations(seeded_conn) -> None:
    conn, ids = seeded_conn
    run_id = recompute_indicators(conn, _snapshot(), layer="l2a")
    assert _status(conn, int(run_id)) == "complete"
    rows = _run_rows(conn, int(run_id))
    assert rows, "l2a run must publish indicator rows"
    kinds = {kind for kind, _ in rows}
    assert kinds == {"corporation", "security"}
    codes = {code for _, code in rows}
    assert codes <= L2A_CODES
    assert EXPECTED_VALUATION_CODES <= codes
    corporations = {row[0] for row in conn.execute("SELECT id FROM l1b_corporation")}
    corp_rows = [r for r in rows if r[0] == "corporation"]
    sec_rows = [r for r in rows if r[0] == "security"]
    assert len(corp_rows) == FUNDAMENTAL_COUNT * len(corporations)
    assert len(sec_rows) == VALUATION_COUNT  # one linked security in the fixture
    assert ids["security"] is not None
    assert _policy(conn, int(run_id))["layer"] == "l2a"


def test_compute_layer_l2b_publishes_empty_complete_run(seeded_conn) -> None:
    conn, _ids = seeded_conn
    run_id = recompute_indicators(conn, _snapshot(), layer="l2b")
    assert _status(conn, int(run_id)) == "complete"
    rows = _run_rows(conn, int(run_id))
    assert rows == []
    assert _policy(conn, int(run_id))["layer"] == "l2b"


def test_compute_layer_all_records_all_and_matches_l2a(seeded_conn) -> None:
    conn, _ids = seeded_conn
    run_all = recompute_indicators(conn, _snapshot(), layer="all")
    run_l2a = recompute_indicators(conn, _snapshot(), layer="l2a")
    assert _status(conn, int(run_all)) == "complete"
    assert _status(conn, int(run_l2a)) == "complete"
    rows_all = _run_rows(conn, int(run_all))
    rows_l2a = _run_rows(conn, int(run_l2a))
    assert {kind for kind, _ in rows_all} == {"corporation", "security"}
    assert sorted(rows_all) == sorted(rows_l2a)
    assert _policy(conn, int(run_all))["layer"] == "all"


def test_screen_on_l2a_run_resolves_valuation_terms(seeded_conn) -> None:
    conn, ids = seeded_conn
    run_id = recompute_indicators(conn, _snapshot(), layer="l2a")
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
    # Valuation is L2a now; fixture seeds marcap so PER resolves.
    assert term_status["price_to_earnings_ratio"] == "ok"
    assert term_status["return_on_equity"] == "ok"
    assert term_status["free_cash_flow"] == "ok"
