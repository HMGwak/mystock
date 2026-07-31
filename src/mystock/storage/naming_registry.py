"""Canonical naming registry: the single source of truth for metric codes.

The registry lives in ``data/db/mapping.db`` (table ``canonical_metric``),
separate from the main DB: it is reference data, not ingest output. The
frozen ``CANONICAL_REGISTRY`` tuple below mirrors the table row-for-row and
drives bootstrap creation: when mapping.db is missing it is created and
seeded from the fallback, and every load asserts the table equals the
fallback. No fuzzy naming variants exist anywhere else in the codebase.

Schema::

    canonical_metric(
        code TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('account','indicator','both')),
        name_ko TEXT NOT NULL,
        name_en TEXT NOT NULL,
        aka TEXT NOT NULL DEFAULT '',
        statement_kind TEXT,
        unit TEXT,
        layer TEXT NOT NULL DEFAULT 'statements'
            CHECK(layer IN ('statements','market')),
        added_version TEXT NOT NULL DEFAULT '1',
        PRIMARY KEY(code)
    )

``layer`` marks the L2 split: ``statements`` (L2a, derived purely from parsed
financial statements) vs ``market`` (L2b, coupled to market data; only the 4
price_to_* valuation indicators - deferred).

stdlib-only (sqlite3/pathlib) so the pure account-mapping layer can load it
without pulling in pydantic settings or the main-DB layer.
"""

import sqlite3
from pathlib import Path
from typing import Final, NamedTuple

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_MAPPING_DB_PATH: Final = PROJECT_ROOT / "data" / "db" / "mapping.db"

REGISTRY_VERSION: Final = "1"


class RegistryRow(NamedTuple):
    """One canonical_metric row. ``None`` mirrors a SQL NULL."""

    code: str
    kind: str  # 'account' | 'indicator' | 'both'
    name_ko: str
    name_en: str
    aka: str
    statement_kind: str | None
    unit: str | None
    layer: str = "statements"  # 'statements' (L2a) | 'market' (L2b)


# Frozen fallback: mirrors the seeded registry exactly (order included).
CANONICAL_REGISTRY: Final[tuple[RegistryRow, ...]] = (
    # --- Accounts (balance sheet) ---
    RegistryRow("total_assets", "account", "자산총계", "Total Assets",
                "Assets, ifrs-full_Assets, dart_TotalAssets", "BS", "KRW"),
    RegistryRow("total_liabilities", "account", "부채총계", "Total Liabilities",
                "Liabilities, ifrs-full_Liabilities", "BS", "KRW"),
    RegistryRow("total_equity", "account", "자본총계", "Total Equity",
                "Equity, shareholders' equity, ifrs-full_Equity", "BS", "KRW"),
    RegistryRow("current_assets", "account", "유동자산", "Current Assets",
                "ifrs-full_CurrentAssets", "BS", "KRW"),
    RegistryRow("current_liabilities", "account", "유동부채", "Current Liabilities",
                "ifrs-full_CurrentLiabilities", "BS", "KRW"),
    RegistryRow("non_current_assets", "account", "비유동자산", "Non-current Assets",
                "long-term assets, ifrs-full_NoncurrentAssets", "BS", "KRW"),
    RegistryRow("non_current_liabilities", "account", "비유동부채", "Non-current Liabilities",
                "long-term liabilities, ifrs-full_NoncurrentLiabilities", "BS", "KRW"),
    # --- Accounts (income statement) ---
    RegistryRow("revenue", "account", "매출액", "Revenue",
                "sales, net sales, ifrs-full_Revenue", "IS", "KRW"),
    RegistryRow("cost_of_sales", "account", "매출원가", "Cost of Sales",
                "COGS, cost of goods sold, ifrs-full_CostOfSales", "IS", "KRW"),
    RegistryRow("gross_profit", "account", "매출총이익", "Gross Profit", "", "IS", "KRW"),
    RegistryRow("selling_general_and_administrative_expenses", "account",
                "판매비와관리비", "Selling, General and Administrative Expenses",
                "SG&A, dart_TotalSellingGeneralAdministrativeExpenses", "IS", "KRW"),
    RegistryRow("operating_profit", "account", "영업이익", "Operating Profit",
                "operating income, dart_OperatingIncomeLoss, EBIT", "IS", "KRW"),
    RegistryRow("net_income", "account", "당기순이익", "Net Income",
                "profit for the year, net profit, ifrs-full_ProfitLoss", "IS", "KRW"),
    # --- Accounts (cash flow) ---
    RegistryRow("operating_cash_flow", "both", "영업활동현금흐름", "Operating Cash Flow",
                "CFO, cash flows from operating activities", "CF", "KRW"),
    RegistryRow("purchase_of_property_plant_and_equipment", "account",
                "유형자산의 취득", "Purchase of Property, Plant and Equipment",
                "CAPEX, capital expenditures, PP&E", "CF", "KRW"),
    # --- Accounts (other) ---
    RegistryRow("finance_costs", "account", "금융비용", "Finance Costs",
                "interest expense, ifrs-full_FinanceCosts", "IS", "KRW"),
    RegistryRow("finance_income", "account", "금융수익", "Finance Income",
                "interest income, ifrs-full_FinanceIncome", "IS", "KRW"),
    RegistryRow("inventories", "account", "재고자산", "Inventories",
                "inventory, ifrs-full_Inventories", "BS", "KRW"),
    RegistryRow("trade_receivables", "account", "매출채권", "Trade Receivables",
                "accounts receivable, dart_ShortTermTradeReceivable", "BS", "KRW"),
    RegistryRow("shares_outstanding", "account", "상장주식수", "Shares Outstanding",
                "listed shares (NOT shares issued - excludes treasury)", None, "shares"),
    # --- Indicators ---
    RegistryRow("return_on_equity", "indicator", "자기자본이익률", "Return on Equity",
                "ROE", None, "ratio"),
    RegistryRow("return_on_assets", "indicator", "총자산이익률", "Return on Assets",
                "ROA", None, "ratio"),
    RegistryRow("operating_profit_margin", "indicator", "영업이익률",
                "Operating Profit Margin", "operating margin", None, "ratio"),
    RegistryRow("net_profit_margin", "indicator", "순이익률", "Net Profit Margin",
                "net margin", None, "ratio"),
    RegistryRow("gross_profit_margin", "indicator", "매출총이익률", "Gross Profit Margin",
                "gross margin", None, "ratio"),
    RegistryRow("debt_to_equity_ratio", "indicator", "부채비율", "Debt-to-Equity Ratio",
                "debt ratio, D/E", None, "ratio"),
    RegistryRow("current_ratio", "indicator", "유동비율", "Current Ratio", "", None, "ratio"),
    RegistryRow("interest_coverage_ratio", "indicator", "이자보상배율",
                "Interest Coverage Ratio", "times interest earned, TIE", None, "ratio"),
    RegistryRow("asset_turnover_ratio", "indicator", "총자산회전율", "Asset Turnover Ratio",
                "asset turnover", None, "ratio"),
    RegistryRow("revenue_year_over_year_growth", "indicator", "매출 성장률",
                "Revenue Year-over-Year Growth", "revenue YoY", None, "ratio"),
    RegistryRow("operating_profit_year_over_year_growth", "indicator", "영업이익 성장률",
                "Operating Profit Year-over-Year Growth", "operating profit YoY", None, "ratio"),
    RegistryRow("net_income_year_over_year_growth", "indicator", "순이익 성장률",
                "Net Income Year-over-Year Growth", "net income YoY", None, "ratio"),
    RegistryRow("revenue_compound_annual_growth_rate_3year", "indicator",
                "매출 3년 연평균 성장률",
                "Revenue Compound Annual Growth Rate (3-Year)", "revenue CAGR 3y", None, "ratio"),
    RegistryRow("free_cash_flow", "indicator", "잉여현금흐름", "Free Cash Flow",
                "FCF", None, "KRW"),
    RegistryRow("operating_cash_flow_to_net_income", "indicator",
                "영업현금흐름 대비 순이익", "Operating Cash Flow to Net Income",
                "accruals ratio inverse", None, "ratio"),
    RegistryRow("price_to_earnings_ratio", "indicator", "주가수익비율",
                "Price-to-Earnings Ratio", "PER, P/E", None, "ratio", "market"),
    RegistryRow("price_to_book_ratio", "indicator", "주가순자산비율",
                "Price-to-Book Ratio", "PBR, P/B", None, "ratio", "market"),
    RegistryRow("price_to_sales_ratio", "indicator", "주가매출비율",
                "Price-to-Sales Ratio", "PSR, P/S", None, "ratio", "market"),
    RegistryRow("price_to_cash_flow_ratio", "indicator", "주가현금흐름비율",
                "Price-to-Cash-Flow Ratio", "PCR, P/CF", None, "ratio", "market"),
    RegistryRow("piotroski_f_score", "indicator", "피오트로스키 점수", "Piotroski F-Score",
                "F-score", None, "score"),
)

REGISTERED_CODES: Final[frozenset[str]] = frozenset(row.code for row in CANONICAL_REGISTRY)

_SCHEMA_SQL: Final = """
CREATE TABLE IF NOT EXISTS canonical_metric (
    code TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('account','indicator','both')),
    name_ko TEXT NOT NULL,
    name_en TEXT NOT NULL,
    aka TEXT NOT NULL DEFAULT '',
    statement_kind TEXT,
    unit TEXT,
    layer TEXT NOT NULL DEFAULT 'statements'
        CHECK(layer IN ('statements','market')),
    added_version TEXT NOT NULL DEFAULT '1',
    PRIMARY KEY(code)
)
"""

_INSERT_SQL: Final = (
    "INSERT INTO canonical_metric"
    " (code, kind, name_ko, name_en, aka, statement_kind, unit, layer, added_version)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def seed_mapping_db(path: Path = DEFAULT_MAPPING_DB_PATH) -> None:
    """Create mapping.db and seed canonical_metric from the frozen fallback."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        with conn:
            conn.execute(_SCHEMA_SQL)
            conn.executemany(
                _INSERT_SQL,
                [(*row, REGISTRY_VERSION) for row in CANONICAL_REGISTRY],
            )
    finally:
        conn.close()


def load_registry(path: Path = DEFAULT_MAPPING_DB_PATH) -> tuple[RegistryRow, ...]:
    """Load canonical_metric rows; bootstrap-create the DB when missing.

    The loaded table must equal the frozen fallback exactly (order by code):
    the registry is the only source of names, and any drift is a hard error.
    """
    if not path.exists():
        seed_mapping_db(path)
    conn = sqlite3.connect(path)
    try:
        rows = tuple(
            RegistryRow(*record)
            for record in conn.execute(
                "SELECT code, kind, name_ko, name_en, aka, statement_kind, unit, layer"
                " FROM canonical_metric ORDER BY code"
            )
        )
    finally:
        conn.close()
    expected = tuple(sorted(CANONICAL_REGISTRY, key=lambda row: row.code))
    if rows != expected:
        raise RuntimeError(
            f"mapping.db registry at {path} does not match the frozen fallback: "
            f"{len(rows)} rows vs {len(expected)} expected"
        )
    return rows


if __name__ == "__main__":
    seed_mapping_db()
    print(f"seeded {len(CANONICAL_REGISTRY)} rows into {DEFAULT_MAPPING_DB_PATH}")
