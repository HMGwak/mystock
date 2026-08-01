"""Unit coverage for universe composition rules (plan todo 15).

Fixture DB is built with direct SQL inserts into l1b_corporation /
l1b_corporation_profile / security / l1b_price_daily - the builder reads L1
only, so L1 fixtures are the honest boundary.

Scenarios:
- preferred-share rule table: security-name '우'/'우B'/'우(전환)' variants, a
  department field containing '우선주', code suffixes {5,7,9,K,L,M,N};
  005930 kept, 005935 dropped
- market rule: KOSPI/KOSDAQ only, corp_class fallback when Market is NULL
- price rule: absent from the latest price_daily date -> excluded (delisted/suspended)
- financial separation: KSIC 64-66 excluded from the default universe
- every exclusion carries an explicit reason (no implicit drops)
- malformed input: missing Name/Dept fields, empty snapshot table
- run_screen integration: a financial corp never appears as passed in the
  default_balanced export, and its l2_screen_result records the reason
"""

import json
import sqlite3
from pathlib import Path

import pytest

from mystock.db.storage.database import connect
from mystock.db.storage.schema import apply_schema
from mystock.reference.sectors import is_financial
from mystock.screening.scorecards import DEFAULT_BALANCED
from mystock.screening.service import run_screen
from mystock.screening.universe import (
    Universe,
    build_default_universe,
    classify_preferred,
)

TS = "2026-07-30T00:00:00+00:00"
SNAPSHOT_DATE = "2026-07-30"


@pytest.fixture
def db_conn(tmp_path: Path) -> sqlite3.Connection:
    conn = connect(tmp_path / "universe.db")
    apply_schema(conn)
    yield conn
    conn.close()


def _add_corp(
    conn: sqlite3.Connection,
    name: str,
    *,
    corp_class: str | None = "Y",
    industry_code: str | None = "26111",
) -> int:
    cursor = conn.execute(
        "INSERT INTO l1b_corporation (corp_code, corp_name, created_at) VALUES (?, ?, ?)",
        (f"{abs(hash(name)) % 10**8:08d}", name, TS),
    )
    corp_id = int(cursor.lastrowid)
    conn.execute(
        "INSERT INTO l1b_corporation_profile (corporation_id, corp_class, industry_code,"
        " fiscal_month, updated_at) VALUES (?, ?, ?, 12, ?)",
        (corp_id, corp_class, industry_code, TS),
    )
    return corp_id


def _add_security(
    conn: sqlite3.Connection,
    corp_id: int,
    stock_code: str,
    name: str,
    market: str | None,
    *,
    snapshot_date: str | None = SNAPSHOT_DATE,
) -> None:
    cursor = conn.execute(
        "INSERT INTO l1b_security (corporation_id, stock_code, security_name, market,"
        " created_at) VALUES (?, ?, ?, ?, ?)",
        (corp_id, stock_code, name, market, TS),
    )
    if snapshot_date is not None:
        conn.execute(
            "INSERT INTO l1b_price_daily (security_id, trade_date, open_text, high_text,"
            " low_text, close_text, volume_text, amount_text, marcap_text,"
            " listed_shares_text, source, first_ingested_at)"
            " VALUES (?, ?, NULL, NULL, NULL, '1000', NULL, NULL, NULL, NULL, 'krx', ?)",
            (int(cursor.lastrowid), snapshot_date, TS),
        )


def _reasons(universe: Universe, corp_id: int) -> list[str]:
    return sorted(e.reason for e in universe.exclusions if e.corporation_id == corp_id)


# --- preferred-share rule table (pure) ----------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("삼성전자", None),  # 005930-style common share: kept
        ("삼성전자우", "preferred_name_pattern"),  # 005935-style: dropped
        ("현대차2우B", "preferred_name_pattern"),
        ("대한항공우(전환)", "preferred_name_pattern"),
        ("미래에셋증권2우B ", "preferred_name_pattern"),  # trailing whitespace tolerated
    ],
)
def test_preferred_name_variants(name: str, expected: str | None) -> None:
    assert classify_preferred(name, None, "005930") == expected


def test_preferred_dept_label() -> None:
    assert classify_preferred("일반기업", "우선주", "005930") == "preferred_dept_label"
    assert classify_preferred("일반기업", "보통주", "005930") is None


@pytest.mark.parametrize("suffix", ["5", "7", "9", "K", "L", "M", "N"])
def test_preferred_code_suffixes(suffix: str) -> None:
    assert classify_preferred("일반기업", None, f"00593{suffix}") == "preferred_code_suffix"


def test_common_code_suffixes_kept() -> None:
    for suffix in "0123468":
        assert classify_preferred("삼성전자", None, f"00593{suffix}") is None


def test_classify_preferred_malformed_input() -> None:
    # Missing Name/Dept fields must not explode and must not implicitly exclude.
    assert classify_preferred(None, None, None) is None
    assert classify_preferred("", "", "") is None
    assert classify_preferred(None, None, "005935") == "preferred_code_suffix"
    assert classify_preferred("삼성전자우", None, None) == "preferred_name_pattern"


def test_is_financial() -> None:
    assert is_financial("64111")  # 은행
    assert is_financial("65111")  # 보험
    assert is_financial("66199")  # 금융 지원
    assert not is_financial("26111")
    assert not is_financial(None)
    assert not is_financial("")


# --- universe builder ----------------------------------------------------------


def test_samsung_fixture_005930_kept_005935_dropped(db_conn: sqlite3.Connection) -> None:
    common_id = _add_corp(db_conn, "삼성전자")
    _add_security(db_conn, common_id, "005930", "삼성전자", "KOSPI")
    preferred_corp_id = _add_corp(db_conn, "삼성전자우선주")
    _add_security(db_conn, preferred_corp_id, "005935", "삼성전자우", "KOSPI")
    db_conn.commit()

    universe = build_default_universe(db_conn)

    assert common_id in universe.included
    assert preferred_corp_id not in universe.included
    # First matching rule in the table (name pattern) is the recorded reason.
    assert _reasons(universe, preferred_corp_id) == ["preferred_name_pattern"]


def test_preferred_share_class_does_not_drop_common_corp(db_conn: sqlite3.Connection) -> None:
    # One corporation with both share classes: the preferred line is dropped
    # at security level; the corporation stays via its common share.
    corp_id = _add_corp(db_conn, "삼성전자")
    _add_security(db_conn, corp_id, "005930", "삼성전자", "KOSPI")
    _add_security(db_conn, corp_id, "005935", "삼성전자우", "KOSPI")
    db_conn.commit()

    universe = build_default_universe(db_conn)
    assert corp_id in universe.included
    assert universe.exclusions == ()


def test_market_rule_excludes_konex_and_unknown(db_conn: sqlite3.Connection) -> None:
    konex_id = _add_corp(db_conn, "코넥스기업", corp_class="N")
    _add_security(db_conn, konex_id, "123450", "코넥스기업", "KONEX")
    no_market_id = _add_corp(db_conn, "기타법인", corp_class="E")
    _add_security(db_conn, no_market_id, "234560", "기타법인", None)
    db_conn.commit()

    universe = build_default_universe(db_conn)
    assert _reasons(universe, konex_id) == ["market_not_listed"]
    assert _reasons(universe, no_market_id) == ["market_not_listed"]


def test_market_rule_corp_class_fallback(db_conn: sqlite3.Connection) -> None:
    # security.market not stored (NULL): corp_class Y/K still lists the corp.
    kospi_id = _add_corp(db_conn, "유가기업", corp_class="Y")
    _add_security(db_conn, kospi_id, "111110", "유가기업", None)
    kosdaq_id = _add_corp(db_conn, "코스닥기업", corp_class="K")
    _add_security(db_conn, kosdaq_id, "222220", "코스닥기업", "KOSDAQ")
    db_conn.commit()

    universe = build_default_universe(db_conn)
    assert kospi_id in universe.included
    assert kosdaq_id in universe.included


def test_absent_from_latest_snapshot_excluded(db_conn: sqlite3.Connection) -> None:
    live_id = _add_corp(db_conn, "거래중")
    _add_security(db_conn, live_id, "333330", "거래중", "KOSPI")
    stale_id = _add_corp(db_conn, "상폐추정")
    _add_security(db_conn, stale_id, "444440", "상폐추정", "KOSPI", snapshot_date="2026-07-01")
    ghost_id = _add_corp(db_conn, "미관측")
    _add_security(db_conn, ghost_id, "555550", "미관측", "KOSPI", snapshot_date=None)
    db_conn.commit()

    universe = build_default_universe(db_conn)
    assert live_id in universe.included
    assert _reasons(universe, stale_id) == ["absent_from_latest_snapshot"]
    assert _reasons(universe, ghost_id) == ["absent_from_latest_snapshot"]


def test_empty_snapshot_excludes_everything_with_reason(db_conn: sqlite3.Connection) -> None:
    corp_id = _add_corp(db_conn, "삼성전자")
    _add_security(db_conn, corp_id, "005930", "삼성전자", "KOSPI", snapshot_date=None)
    db_conn.commit()

    universe = build_default_universe(db_conn)
    assert universe.included == frozenset()
    assert _reasons(universe, corp_id) == ["absent_from_latest_snapshot"]


def test_financial_separated_from_default_universe(db_conn: sqlite3.Connection) -> None:
    bank_id = _add_corp(db_conn, "신한은행", industry_code="64111")
    _add_security(db_conn, bank_id, "055550", "신한지주", "KOSPI")
    insurer_id = _add_corp(db_conn, "삼성생명", industry_code="65111")
    _add_security(db_conn, insurer_id, "032830", "삼성생명", "KOSPI")
    db_conn.commit()

    universe = build_default_universe(db_conn)
    assert bank_id not in universe.included
    assert insurer_id not in universe.included
    assert _reasons(universe, bank_id) == ["financial_sector"]
    detail = next(
        e.detail for e in universe.exclusions if e.corporation_id == bank_id
    )
    assert "financial_basic" in detail  # placeholder for the future spec


def test_no_linked_security_excluded_with_reason(db_conn: sqlite3.Connection) -> None:
    corp_id = _add_corp(db_conn, "비상장오류")
    db_conn.commit()

    universe = build_default_universe(db_conn)
    assert corp_id not in universe.included
    assert _reasons(universe, corp_id) == ["no_linked_security"]


def test_every_exclusion_has_a_reason(db_conn: sqlite3.Connection) -> None:
    # No implicit exclusions: the exclusion list must explain every dropped corp.
    for name, kwargs, code, sec_name, market in [
        ("보통주", {}, "005930", "보통주", "KOSPI"),
        ("우선주법인", {}, "005935", "삼성전자우", "KOSPI"),
        ("코넥스", {"corp_class": "N"}, "123450", "코넥스", "KONEX"),
        ("은행", {"industry_code": "64111"}, "055550", "신한지주", "KOSPI"),
        ("상폐", {}, "444440", "상폐", "KOSPI"),
    ]:
        corp_id = _add_corp(db_conn, name, **kwargs)
        snapshot = None if name == "상폐" else SNAPSHOT_DATE
        _add_security(db_conn, corp_id, code, sec_name, market, snapshot_date=snapshot)
    db_conn.commit()

    universe = build_default_universe(db_conn)
    excluded_corps = {e.corporation_id for e in universe.exclusions}
    all_corps = {
        row[0] for row in db_conn.execute("SELECT id FROM l1b_corporation").fetchall()
    }
    # Every corporation is either included or has at least one recorded reason.
    assert excluded_corps | set(universe.included) == all_corps
    assert excluded_corps.isdisjoint(universe.included)
    for exclusion in universe.exclusions:
        assert exclusion.reason
        assert exclusion.detail


# --- run_screen integration ------------------------------------------------------


def _add_indicator_run(conn: sqlite3.Connection, corp_ids: list[int]) -> None:
    cursor = conn.execute(
        "INSERT INTO l2_compute_run (available_as_of, ingested_through, formula_set_version,"
        " account_map_version, selection_policy_json, input_fingerprint, status,"
        " detail_json, started_at, finished_at)"
        " VALUES (?, ?, '1', '1', '{}', ?, 'complete', NULL, ?, ?)",
        (TS, TS, "ab" * 32, TS, TS),
    )
    run_id = int(cursor.lastrowid)
    passing = {
        "debt_to_equity_ratio": "0.5",
        "current_ratio": "1.5",
        "operating_profit_margin": "0.1",
        "return_on_equity": "0.12",
        "piotroski_f_score": "7",
        "price_to_earnings_ratio": "10",
        "free_cash_flow": "100",
    }
    for corp_id in corp_ids:
        for code, value in passing.items():
            conn.execute(
                "INSERT INTO l2_indicator_value (compute_run_id, subject_kind, subject_id,"
                " indicator_code, basis, value_text, status, reason_code, input_refs_json,"
                " created_at) VALUES (?, 'corporation', ?, ?, 'annual', ?, 'ok', NULL,"
                " '[]', ?)",
                (run_id, corp_id, code, value, TS),
            )


def test_financial_corp_never_passes_default_export(db_conn: sqlite3.Connection) -> None:
    industrial_id = _add_corp(db_conn, "제조업")
    _add_security(db_conn, industrial_id, "005930", "삼성전자", "KOSPI")
    bank_id = _add_corp(db_conn, "은행", industry_code="64111")
    _add_security(db_conn, bank_id, "055550", "신한지주", "KOSPI")
    _add_indicator_run(db_conn, [industrial_id, bank_id])
    db_conn.commit()

    screen_run_id = run_screen(db_conn, DEFAULT_BALANCED)
    rows = db_conn.execute(
        "SELECT corporation_id, passed, rank, details_json FROM l2_screen_result"
        " WHERE screen_run_id = ?",
        (screen_run_id,),
    ).fetchall()
    results = {r[0]: (r[1], r[2], json.loads(r[3])) for r in rows}

    # Same perfect indicators, but the bank is universe-excluded: passed=0,
    # no rank, and the recorded reason explains the drop.
    assert results[industrial_id][0] == 1
    assert results[industrial_id][1] == 1
    assert results[bank_id][0] == 0
    assert results[bank_id][1] is None
    reasons = results[bank_id][2]["universe_exclusion"]["reasons"]
    assert [r["reason"] for r in reasons] == ["financial_sector"]
    assert "filters" not in results[bank_id][2]  # never evaluated against the spec
