"""Shared fixture-building helpers for the compute-engine integration tests.

Both ``test_compute_engine.py`` and ``test_compute_layer_selection.py`` seed
the same L1b fixture (one corporation with two annual filings + a linked
security, plus a second corporation with a filing but no profile/security)
and need the same expected-row-count constants; kept here instead of one
test file importing from another.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from mystock.compute.catalog import CATALOG_A, CATALOG_B
from mystock.compute.context import SnapshotSpec
from mystock.compute.definitions import ValuationDefinition

AS_OF = datetime(2026, 7, 1, tzinfo=UTC)
NOW = datetime(2026, 7, 30, 12, 0, tzinfo=UTC)
FUNDAMENTAL_COUNT = len(CATALOG_A) + len(CATALOG_B) - sum(
    1 for d in CATALOG_B if isinstance(d, ValuationDefinition)
)
VALUATION_COUNT = sum(1 for d in CATALOG_B if isinstance(d, ValuationDefinition))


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
