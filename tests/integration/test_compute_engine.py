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

from mystock.indicators.accounts import ACCOUNT_MAP_VERSION
from mystock.indicators.catalog import CATALOG_A, CATALOG_B, FORMULA_SET_VERSION
from mystock.indicators.models import SnapshotSpec
from mystock.indicators.service import recompute_indicators
from mystock.indicators.terms import ValuationDefinition
from mystock.storage.database import connect
from mystock.storage.schema import apply_schema

AS_OF = datetime(2026, 7, 1, tzinfo=UTC)
NOW = datetime(2026, 7, 30, 12, 0, tzinfo=UTC)
FUNDAMENTAL_COUNT = len(CATALOG_A) + len(CATALOG_B) - sum(
    1 for d in CATALOG_B if isinstance(d, ValuationDefinition)
)
VALUATION_COUNT = sum(1 for d in CATALOG_B if isinstance(d, ValuationDefinition))

# Hand-computed expectations for the fixture below (all amounts unit_multiplier=1):
# FY2025: net_income 180, equity avg (1000+1200)/2=1100 -> roe = 180/1100
ROE_2025 = Decimal(180) / Decimal(1100)
# FY2025 current assets 1000 / current liabilities 500
CURRENT_RATIO_2025 = Decimal(1000) / Decimal(500)
# revenue yoy: (1200-1000)/1000
REVENUE_YOY = Decimal("0.2")
# marcap 3600 / net_income 180 = 20
PER = Decimal(20)


def _snapshot(as_of: datetime = AS_OF) -> SnapshotSpec:
    return SnapshotSpec(available_as_of=as_of, ingested_through=NOW)


def _add_filing(
    conn: sqlite3.Connection,
    corp_id: int,
    receipt_no: str,
    year: str,
    accepted_at: str,
    *,
    created_at: str = "2026-03-02T00:00:00.000Z",
    is_amendment: int = 0,
) -> int:
    cursor = conn.execute(
        "INSERT INTO l1b_filing (corporation_id, receipt_no, business_year, report_code,"
        " statement_scope, accepted_at, is_amendment, created_at)"
        " VALUES (?, ?, ?, '11011', 'CFS', ?, ?, ?)",
        (corp_id, receipt_no, year, accepted_at, is_amendment, created_at),
    )
    return int(cursor.lastrowid)


def _add_period(
    conn: sqlite3.Connection,
    filing_id: int,
    statement: str,
    semantics: str,
    role: str,
    start: str | None,
    end: str,
) -> int:
    duration = None
    if start is not None:
        duration = (
            datetime.strptime(end, "%Y-%m-%d") - datetime.strptime(start, "%Y-%m-%d")
        ).days
    cursor = conn.execute(
        "INSERT INTO l1b_report_period (filing_id, statement_kind, source_column,"
        " period_role, value_semantics, period_start, period_end, duration_days)"
        " VALUES (?, ?, 'thstrm_amount', ?, ?, ?, ?, ?)",
        (filing_id, statement, role, semantics, start, end, duration),
    )
    return int(cursor.lastrowid)


def _add_values(
    conn: sqlite3.Connection, period_id: int, values: list[tuple[str, str, str]]
) -> None:
    """values: (source_account_id, account_name, amount)."""
    for ordinal, (account_id, name, amount) in enumerate(values):
        conn.execute(
            "INSERT INTO l1b_account_value (report_period_id, row_ordinal, statement_scope,"
            " source_account_id, account_name, amount_text, currency, unit_multiplier)"
            " VALUES (?, ?, 'CFS', ?, ?, ?, 'KRW', 1)",
            (period_id, ordinal, account_id, name, amount),
        )


def _bs(values: dict[str, str]) -> list[tuple[str, str, str]]:
    ids = {
        "total_assets": ("ifrs-full_Assets", "자산총계"),
        "total_liabilities": ("ifrs-full_Liabilities", "부채총계"),
        "total_equity": ("ifrs-full_Equity", "자본총계"),
        "current_assets": ("ifrs-full_CurrentAssets", "유동자산"),
        "current_liabilities": ("ifrs-full_CurrentLiabilities", "유동부채"),
    }
    return [(ids[k][0], ids[k][1], v) for k, v in values.items()]


def _is(values: dict[str, str]) -> list[tuple[str, str, str]]:
    ids = {
        "revenue": ("ifrs-full_Revenue", "매출액"),
        "operating_profit": ("dart_OperatingIncomeLoss", "영업이익"),
        "net_income": ("ifrs-full_ProfitLoss", "당기순이익"),
        "gross_profit": ("ifrs-full_GrossProfit", "매출총이익"),
        "finance_costs": ("ifrs-full_FinanceCosts", "이자비용"),
    }
    return [(ids[k][0], ids[k][1], v) for k, v in values.items()]


def _cf(operating_cf: str, capex: str) -> list[tuple[str, str, str]]:
    return [
        (
            "ifrs-full_CashFlowsFromUsedInOperatingActivities",
            "영업활동현금흐름",
            operating_cf,
        ),
        (
            "ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
            "유형자산의 취득",
            capex,
        ),
    ]


def _seed(conn: sqlite3.Connection, *, amended: bool = False) -> dict[str, int]:
    """Build the fixture. amended=True also inserts the post-as-of amendment."""
    ts = "2026-03-02T00:00:00.000Z"
    corp1 = conn.execute(
        "INSERT INTO l1b_corporation (corp_code, corp_name, created_at)"
        " VALUES ('00126380', '알파산업', ?)",
        (ts,),
    ).lastrowid
    conn.execute(
        "INSERT INTO l1b_corporation_profile (corporation_id, corp_class, industry_code,"
        " fiscal_month, updated_at) VALUES (?, 'Y', '26', 12, ?)",
        (corp1, ts),
    )
    security = conn.execute(
        "INSERT INTO l1b_security (corporation_id, stock_code, security_name, market,"
        " created_at) VALUES (?, '000001', '알파산업', 'KOSPI', ?)",
        (corp1, ts),
    ).lastrowid
    # corp2: filing present, but NO profile and NO security (malformed-input probe)
    corp2 = conn.execute(
        "INSERT INTO l1b_corporation (corp_code, corp_name, created_at)"
        " VALUES ('00199999', '베타상사', ?)",
        (ts,),
    ).lastrowid

    # FY2024 annual report (accepted 2025-03-01): current 2024 + comparative 2023.
    f2024 = _add_filing(conn, corp1, "20250301000001", "2024", "2025-03-01")
    _add_values(
        conn,
        _add_period(conn, f2024, "BS", "instant", "current", None, "2024-12-31"),
        _bs(
            {
                "total_assets": "2000",
                "total_liabilities": "1000",
                "total_equity": "1000",
                "current_assets": "800",
                "current_liabilities": "400",
            }
        ),
    )
    _add_values(
        conn,
        _add_period(conn, f2024, "BS", "instant", "comparative", None, "2023-12-31"),
        _bs(
            {
                "total_assets": "1800",
                "total_liabilities": "900",
                "total_equity": "900",
                "current_assets": "720",
                "current_liabilities": "360",
            }
        ),
    )
    _add_values(
        conn,
        _add_period(conn, f2024, "IS", "annual", "current", "2024-01-01", "2024-12-31"),
        _is(
            {
                "revenue": "1000",
                "operating_profit": "200",
                "net_income": "150",
                "gross_profit": "400",
                "finance_costs": "50",
            }
        ),
    )
    _add_values(
        conn,
        _add_period(conn, f2024, "CF", "annual", "current", "2024-01-01", "2024-12-31"),
        _cf("180", "-60"),
    )

    # FY2025 annual report (accepted 2026-03-01).
    f2025 = _add_filing(conn, corp1, "20260301000001", "2025", "2026-03-01")
    _add_values(
        conn,
        _add_period(conn, f2025, "BS", "instant", "current", None, "2025-12-31"),
        _bs(
            {
                "total_assets": "2400",
                "total_liabilities": "1200",
                "total_equity": "1200",
                "current_assets": "1000",
                "current_liabilities": "500",
            }
        ),
    )
    _add_values(
        conn,
        _add_period(conn, f2025, "IS", "annual", "current", "2025-01-01", "2025-12-31"),
        _is(
            {
                "revenue": "1200",
                "operating_profit": "240",
                "net_income": "180",
                "gross_profit": "480",
                "finance_costs": "40",
            }
        ),
    )
    _add_values(
        conn,
        _add_period(conn, f2025, "CF", "annual", "current", "2025-01-01", "2025-12-31"),
        _cf("220", "-80"),
    )

    # corp2 minimal annual filing (no profile/security): must not crash the run.
    f_corp2 = _add_filing(conn, corp2, "20260301000009", "2025", "2026-03-01")
    _add_values(
        conn,
        _add_period(conn, f_corp2, "IS", "annual", "current", "2025-01-01", "2025-12-31"),
        _is({"revenue": "500", "net_income": "50"}),
    )

    # KRX-backed daily prices for corp1's security (latest trade date 2026-06-30).
    conn.execute(
        "INSERT INTO l1b_price_daily (security_id, trade_date, open_text, high_text,"
        " low_text, close_text, volume_text, amount_text, marcap_text,"
        " listed_shares_text, source, first_ingested_at)"
        " VALUES (?, '2026-06-29', NULL, NULL, NULL, '90', NULL, NULL, '3500',"
        " '40', 'krx', '2026-06-29T09:00:00.000Z')",
        (security,),
    )
    conn.execute(
        "INSERT INTO l1b_price_daily (security_id, trade_date, open_text, high_text,"
        " low_text, close_text, volume_text, amount_text, marcap_text,"
        " listed_shares_text, source, first_ingested_at)"
        " VALUES (?, '2026-06-30', NULL, NULL, NULL, '91', NULL, NULL, '3600',"
        " '40', 'krx', '2026-06-30T09:00:00.000Z')",
        (security,),
    )

    if amended:
        # Amendment of the FY2025 report, accepted AFTER AS_OF: net_income 999.
        f_amend = _add_filing(
            conn, corp1, "20260801000001", "2025", "2026-08-01", is_amendment=1
        )
        _add_values(
            conn,
            _add_period(conn, f_amend, "BS", "instant", "current", None, "2025-12-31"),
            _bs(
                {
                    "total_assets": "2400",
                    "total_liabilities": "1200",
                    "total_equity": "1200",
                    "current_assets": "1000",
                    "current_liabilities": "500",
                }
            ),
        )
        _add_values(
            conn,
            _add_period(
                conn, f_amend, "IS", "annual", "current", "2025-01-01", "2025-12-31"
            ),
            _is(
                {
                    "revenue": "1200",
                    "operating_profit": "240",
                    "net_income": "999",
                    "gross_profit": "480",
                    "finance_costs": "40",
                }
            ),
        )
        _add_values(
            conn,
            _add_period(
                conn, f_amend, "CF", "annual", "current", "2025-01-01", "2025-12-31"
            ),
            _cf("220", "-80"),
        )

    conn.commit()
    return {"corp1": corp1, "corp2": corp2, "security": security}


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

    monkeypatch.setattr("mystock.indicators.service.compute_company_indicators", boom)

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
