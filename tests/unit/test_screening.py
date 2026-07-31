"""Unit coverage for the screening engine (plan todo 14).

Fixture DB is built with direct SQL inserts: corporation rows plus
l2_compute_run + l2_indicator_value rows written by hand (no ingestion round-trip).
The screen engine reads L2 only, so L2 fixtures are the honest boundary.

Scenarios:
- filter pass/fail against fixture indicators
- weighted binary sum hand-verified against default_balanced
- same spec -> same canonical sha256; changed weight -> different hash
- missing=fail / missing=pass / neutral policy behavior on non-ok rows
- details_json carries per-filter and per-term evidence + reasons
- stale state: a superseded complete run is never picked implicitly;
  an explicit run id is honored; a failed newer run is skipped
- malformed input: empty complete run -> zero results; no complete run -> error
"""

import json
import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest

from mystock.db.storage.database import connect
from mystock.db.storage.schema import apply_schema
from mystock.screening.models import (
    FilterRule,
    ScorecardSpec,
    ScoreTerm,
    canonical_json,
    max_score,
    spec_sha256,
)
from mystock.screening.scorecards import DEFAULT_BALANCED
from mystock.screening.service import ScreeningError, run_screen

TS = "2026-07-30T00:00:00+00:00"


@pytest.fixture
def db_conn(tmp_path: Path) -> sqlite3.Connection:
    conn = connect(tmp_path / "screen.db")
    apply_schema(conn)
    yield conn
    conn.close()


def _add_corporation(conn: sqlite3.Connection, name: str) -> int:
    cursor = conn.execute(
        "INSERT INTO l1b_corporation (corp_code, corp_name, created_at) VALUES (?, ?, ?)",
        (f"{abs(hash(name)) % 10**8:08d}", name, TS),
    )
    corp_id = int(cursor.lastrowid)
    # DEFAULT_BALANCED now composes the default universe (todo 15): every
    # screened fixture corp needs a non-financial profile, a KOSPI-listed
    # common-share security, and a row in the latest market snapshot.
    conn.execute(
        "INSERT INTO l1b_corporation_profile (corporation_id, corp_class, industry_code,"
        " fiscal_month, updated_at) VALUES (?, 'Y', '26111', 12, ?)",
        (corp_id, TS),
    )
    sec_cursor = conn.execute(
        "INSERT INTO l1b_security (corporation_id, stock_code, security_name, market,"
        " created_at) VALUES (?, ?, ?, 'KOSPI', ?)",
        (corp_id, f"{abs(hash(name)) % 10**5:05d}0", name, TS),
    )
    conn.execute(
        "INSERT INTO l1b_price_daily (security_id, trade_date, open_text, high_text,"
        " low_text, close_text, volume_text, amount_text, marcap_text,"
        " listed_shares_text, source, first_ingested_at)"
        " VALUES (?, '2026-07-30', NULL, NULL, NULL, '1000', NULL, NULL, NULL,"
        " NULL, 'krx', ?)",
        (int(sec_cursor.lastrowid), TS),
    )
    return corp_id


def _add_compute_run(conn: sqlite3.Connection, status: str = "complete") -> int:
    cursor = conn.execute(
        "INSERT INTO l2_compute_run (available_as_of, ingested_through, formula_set_version,"
        " account_map_version, selection_policy_json, input_fingerprint, status,"
        " detail_json, started_at, finished_at)"
        " VALUES (?, ?, '1', '1', '{}', ?, ?, NULL, ?, ?)",
        (TS, TS, "ab" * 32, status, TS, TS),
    )
    return int(cursor.lastrowid)


def _add_indicator(
    conn: sqlite3.Connection,
    run_id: int,
    corp_id: int,
    code: str,
    value: str | None,
    status: str = "ok",
    reason_code: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO l2_indicator_value (compute_run_id, subject_kind, subject_id,"
        " indicator_code, basis, value_text, status, reason_code, input_refs_json,"
        " created_at) VALUES (?, 'corporation', ?, ?, 'annual', ?, ?, ?, '[]', ?)",
        (run_id, corp_id, code, value, status, reason_code, TS),
    )


def _seed_corp(
    conn: sqlite3.Connection, run_id: int, corp_id: int, values: dict[str, tuple[str, str]]
) -> None:
    """values: indicator_code -> (value_text, status)."""
    for code, (value, status) in values.items():
        _add_indicator(
            conn,
            run_id,
            corp_id,
            code,
            value if status == "ok" else None,
            status,
            "missing_input" if status != "ok" else None,
        )


# Hand-computed expectations for corp "winner" against DEFAULT_BALANCED:
# filters: debt 0.5<2 ok, current 1.5>1 ok, op_margin 0.1>0 ok -> passed
# terms:   roe 0.12>=0.1 (+0.25), f_score 7>=6 (+0.25), debt 0.5<1 (+0.2),
#          per 10 in (0,15] (+0.15), fcf 100>0 (+0.15)  -> total 1.0 / max 1.0
WINNER = {
    "debt_to_equity_ratio": ("0.5", "ok"),
    "current_ratio": ("1.5", "ok"),
    "operating_profit_margin": ("0.1", "ok"),
    "return_on_equity": ("0.12", "ok"),
    "piotroski_f_score": ("7", "ok"),
    "price_to_earnings_ratio": ("10", "ok"),
    "free_cash_flow": ("100", "ok"),
}
# "leveraged": debt 2.5 fails the <2 filter; scores only fcf term (0.15).
LEVERAGED = {
    "debt_to_equity_ratio": ("2.5", "ok"),
    "current_ratio": ("1.5", "ok"),
    "operating_profit_margin": ("0.1", "ok"),
    "return_on_equity": ("0.05", "ok"),
    "piotroski_f_score": ("4", "ok"),
    "price_to_earnings_ratio": ("30", "ok"),
    "free_cash_flow": ("50", "ok"),
}
# "opaque": roe row status=missing -> term scores missing_score (0); still
# passes filters and scores f_score (0.25) + debt (0.2) + per (0.15) = 0.60.
OPAQUE = {
    "debt_to_equity_ratio": ("0.8", "ok"),
    "current_ratio": ("2", "ok"),
    "operating_profit_margin": ("0.2", "ok"),
    "return_on_equity": (None, "missing"),
    "piotroski_f_score": ("8", "ok"),
    "price_to_earnings_ratio": ("12", "ok"),
    "free_cash_flow": ("-10", "ok"),
}


def _seed_three_corps(conn: sqlite3.Connection, run_id: int) -> dict[str, int]:
    corps = {name: _add_corporation(conn, name) for name in ("winner", "leveraged", "opaque")}
    _seed_corp(conn, run_id, corps["winner"], WINNER)
    _seed_corp(conn, run_id, corps["leveraged"], LEVERAGED)
    _seed_corp(conn, run_id, corps["opaque"], OPAQUE)
    conn.commit()
    return corps


def _results(conn: sqlite3.Connection, screen_run_id: int) -> dict[int, tuple]:
    rows = conn.execute(
        "SELECT corporation_id, passed, rank, score_text, details_json"
        " FROM l2_screen_result WHERE screen_run_id = ?",
        (screen_run_id,),
    ).fetchall()
    return {r[0]: (r[1], r[2], r[3], json.loads(r[4])) for r in rows}


def test_filters_pass_and_fail(db_conn: sqlite3.Connection) -> None:
    run_id = _add_compute_run(db_conn)
    corps = _seed_three_corps(db_conn, run_id)

    screen_run_id = run_screen(db_conn, DEFAULT_BALANCED)
    results = _results(db_conn, screen_run_id)

    assert results[corps["winner"]][0] == 1
    assert results[corps["opaque"]][0] == 1
    assert results[corps["leveraged"]][0] == 0  # debt_ratio 2.5 fails filter
    debt_detail = next(
        d
        for d in results[corps["leveraged"]][3]["filters"]
        if d["indicator"] == "debt_to_equity_ratio"
    )
    assert debt_detail["outcome"] == "fail"


def test_weighted_sum_hand_verified(db_conn: sqlite3.Connection) -> None:
    run_id = _add_compute_run(db_conn)
    corps = _seed_three_corps(db_conn, run_id)

    screen_run_id = run_screen(db_conn, DEFAULT_BALANCED)
    results = _results(db_conn, screen_run_id)

    assert max_score(DEFAULT_BALANCED) == Decimal("1.00")
    assert Decimal(results[corps["winner"]][2]) == Decimal("1.00")
    assert Decimal(results[corps["leveraged"]][2]) == Decimal("0.15")
    assert Decimal(results[corps["opaque"]][2]) == Decimal("0.60")
    # ranks among passed only: opaque (0.60) outranks nothing; winner is 1.
    assert results[corps["winner"]][1] == 1
    assert results[corps["opaque"]][1] == 2
    assert results[corps["leveraged"]][1] is None


def test_same_spec_same_sha256() -> None:
    rebuilt = ScorecardSpec(
        name="default_balanced",
        version="1",
        universe="default",
        filters=(
            FilterRule("debt_to_equity_ratio", "lt", Decimal("2")),
            FilterRule("current_ratio", "gt", Decimal("1")),
            FilterRule("operating_profit_margin", "gt", Decimal("0")),
        ),
        terms=(
            ScoreTerm(
                "return_on_equity",
                Decimal("0.25"),
                FilterRule("return_on_equity", "gte", Decimal("0.1")),
            ),
            ScoreTerm(
                "piotroski_f_score",
                Decimal("0.25"),
                FilterRule("piotroski_f_score", "gte", Decimal("6")),
            ),
            ScoreTerm(
                "debt_to_equity_ratio",
                Decimal("0.2"),
                FilterRule("debt_to_equity_ratio", "lt", Decimal("1")),
            ),
            ScoreTerm(
                "price_to_earnings_ratio",
                Decimal("0.15"),
                FilterRule("price_to_earnings_ratio", "between", Decimal("0"), Decimal("15")),
            ),
            ScoreTerm(
                "free_cash_flow",
                Decimal("0.15"),
                FilterRule("free_cash_flow", "gt", Decimal("0")),
            ),
        ),
    )
    assert canonical_json(rebuilt) == canonical_json(DEFAULT_BALANCED)
    assert spec_sha256(rebuilt) == spec_sha256(DEFAULT_BALANCED)

    heavier_roe = ScorecardSpec(
        name="default_balanced",
        version="1",
        filters=DEFAULT_BALANCED.filters,
        terms=(
            ScoreTerm(
                "return_on_equity",
                Decimal("0.30"),
                FilterRule("return_on_equity", "gte", Decimal("0.1")),
            ),
            *DEFAULT_BALANCED.terms[1:],
        ),
    )
    assert spec_sha256(heavier_roe) != spec_sha256(DEFAULT_BALANCED)


def test_spec_hash_persisted_on_run(db_conn: sqlite3.Connection) -> None:
    run_id = _add_compute_run(db_conn)
    _seed_three_corps(db_conn, run_id)

    screen_run_id = run_screen(db_conn, DEFAULT_BALANCED)
    row = db_conn.execute(
        "SELECT spec_json, spec_sha256, compute_run_id FROM l2_screen_run WHERE id = ?",
        (screen_run_id,),
    ).fetchone()
    assert row[0] == canonical_json(DEFAULT_BALANCED)
    assert row[1] == spec_sha256(DEFAULT_BALANCED)
    assert row[2] == run_id


def test_missing_fail_policy(db_conn: sqlite3.Connection) -> None:
    run_id = _add_compute_run(db_conn)
    corp_id = _add_corporation(db_conn, "gapped")
    _seed_corp(db_conn, run_id, corp_id, {"return_on_equity": (None, "not_applicable")})
    db_conn.commit()

    spec_fail = ScorecardSpec(
        name="t",
        version="1",
        filters=(FilterRule("return_on_equity", "gte", Decimal("0.1"), missing="fail"),),
        terms=(),
    )
    results = _results(db_conn, run_screen(db_conn, spec_fail))
    assert results[corp_id][0] == 0
    detail = results[corp_id][3]["filters"][0]
    assert detail["outcome"] == "missing_fail"
    assert detail["status"] == "not_applicable"
    assert detail["reason_code"] == "missing_input"

    spec_pass = ScorecardSpec(
        name="t",
        version="1",
        filters=(FilterRule("return_on_equity", "gte", Decimal("0.1"), missing="pass"),),
        terms=(),
    )
    results = _results(db_conn, run_screen(db_conn, spec_pass))
    assert results[corp_id][0] == 1
    assert results[corp_id][3]["filters"][0]["outcome"] == "missing_pass"

    spec_neutral = ScorecardSpec(
        name="t",
        version="1",
        filters=(
            FilterRule("return_on_equity", "gte", Decimal("0.1"), missing="neutral"),
            FilterRule("current_ratio", "gt", Decimal("1")),
        ),
        terms=(),
    )
    # neutral filter abstains; the absent current_ratio row defaults to fail.
    results = _results(db_conn, run_screen(db_conn, spec_neutral))
    assert results[corp_id][0] == 0
    outcomes = {d["indicator"]: d["outcome"] for d in results[corp_id][3]["filters"]}
    assert outcomes == {"return_on_equity": "neutral", "current_ratio": "missing_fail"}


def test_missing_term_scores_missing_score_and_is_recorded(db_conn: sqlite3.Connection) -> None:
    run_id = _add_compute_run(db_conn)
    corps = _seed_three_corps(db_conn, run_id)

    spec = ScorecardSpec(
        name="t",
        version="1",
        filters=(),
        terms=(
            ScoreTerm(
                "return_on_equity",
                Decimal("0.25"),
                FilterRule("return_on_equity", "gte", Decimal("0.1")),
                missing_score=Decimal("0.05"),
            ),
        ),
    )
    results = _results(db_conn, run_screen(db_conn, spec))
    assert Decimal(results[corps["opaque"]][2]) == Decimal("0.05")
    term = results[corps["opaque"]][3]["terms"][0]
    assert term["outcome"] == "missing"
    assert term["reason_code"] == "missing_input"
    assert Decimal(results[corps["winner"]][2]) == Decimal("0.25")


def test_details_json_contains_per_term_reasons(db_conn: sqlite3.Connection) -> None:
    run_id = _add_compute_run(db_conn)
    corps = _seed_three_corps(db_conn, run_id)

    screen_run_id = run_screen(db_conn, DEFAULT_BALANCED)
    details = _results(db_conn, screen_run_id)[corps["winner"]][3]

    assert [t["indicator"] for t in details["terms"]] == [
        "return_on_equity",
        "piotroski_f_score",
        "debt_to_equity_ratio",
        "price_to_earnings_ratio",
        "free_cash_flow",
    ]
    for term in details["terms"]:
        assert term["outcome"] == "pass"
        assert term["status"] == "ok"
        assert Decimal(term["score"]) == Decimal(term["weight"])
    assert [f["indicator"] for f in details["filters"]] == [
        "debt_to_equity_ratio",
        "current_ratio",
        "operating_profit_margin",
    ]
    assert details["total_score"] == "1.00"


def test_latest_complete_run_used_not_superseded(db_conn: sqlite3.Connection) -> None:
    old_run = _add_compute_run(db_conn)
    corps = _seed_three_corps(db_conn, old_run)
    # Newer run flips the winner's debt_ratio so it now fails the filter.
    new_run = _add_compute_run(db_conn)
    flipped = dict(WINNER)
    flipped["debt_to_equity_ratio"] = ("3.0", "ok")
    _seed_corp(db_conn, new_run, corps["winner"], flipped)
    # A failed run newer still must never be picked.
    _add_compute_run(db_conn, status="failed")
    db_conn.commit()

    results = _results(db_conn, run_screen(db_conn, DEFAULT_BALANCED))
    assert set(results) == {corps["winner"]}
    assert results[corps["winner"]][0] == 0  # screen used the NEW run

    # Explicit run id is honored deterministically (superseded run on request).
    explicit = run_screen(db_conn, DEFAULT_BALANCED, compute_run_id=old_run)
    results = _results(db_conn, explicit)
    assert results[corps["winner"]][0] == 1  # old run still passes
    run_row = db_conn.execute(
        "SELECT compute_run_id FROM l2_screen_run WHERE id = ?", (explicit,)
    ).fetchone()
    assert run_row[0] == old_run


def test_explicit_failed_run_rejected(db_conn: sqlite3.Connection) -> None:
    failed_run = _add_compute_run(db_conn, status="failed")
    db_conn.commit()
    with pytest.raises(ScreeningError, match="not complete"):
        run_screen(db_conn, DEFAULT_BALANCED, compute_run_id=failed_run)
    with pytest.raises(ScreeningError, match="does not exist"):
        run_screen(db_conn, DEFAULT_BALANCED, compute_run_id=99999)


def test_empty_compute_run_yields_zero_results(db_conn: sqlite3.Connection) -> None:
    _add_compute_run(db_conn)
    db_conn.commit()
    screen_run_id = run_screen(db_conn, DEFAULT_BALANCED)
    count = db_conn.execute(
        "SELECT COUNT(*) FROM l2_screen_result WHERE screen_run_id = ?", (screen_run_id,)
    ).fetchone()
    assert count[0] == 0


def test_no_complete_run_raises(db_conn: sqlite3.Connection) -> None:
    _add_compute_run(db_conn, status="failed")
    db_conn.commit()
    with pytest.raises(ScreeningError, match="no complete l2_compute_run"):
        run_screen(db_conn, DEFAULT_BALANCED)


def test_rule_validation() -> None:
    with pytest.raises(ValueError, match="operand_upper"):
        FilterRule("price_to_earnings_ratio", "between", Decimal("0"))
    with pytest.raises(ValueError, match="operand < operand_upper"):
        FilterRule("price_to_earnings_ratio", "between", Decimal("15"), Decimal("0"))
    with pytest.raises(ValueError, match="no operand_upper"):
        FilterRule("return_on_equity", "gte", Decimal("0.1"), Decimal("0.2"))
    with pytest.raises(ValueError, match="binary"):
        ScoreTerm(
            "return_on_equity",
            Decimal("1"),
            FilterRule("return_on_equity", "gte", Decimal("0")),
            transform="linear",  # type: ignore[arg-type]
        )
