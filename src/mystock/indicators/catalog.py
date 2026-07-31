"""Indicator catalog assembly: explicit static imports of the 21 modules.

ONE formula set: every DEFINITION shares FORMULA_SET_VERSION "1" and the
annual basis; catalogs A and B are published together per l2_compute_run. NO
dynamic file scanning or importlib anywhere - the list below IS the catalog.

L2a ("statements"): indicators derived purely from parsed financial
statements. L2b ("market"): market-data-coupled valuation ratios.
"""

from typing import Final

from mystock.indicators.l2a import (
    asset_turnover_ratio,
    current_ratio,
    debt_to_equity_ratio,
    free_cash_flow,
    gross_profit_margin,
    interest_coverage_ratio,
    net_income_year_over_year_growth,
    net_profit_margin,
    operating_cash_flow,
    operating_cash_flow_to_net_income,
    operating_profit_margin,
    operating_profit_year_over_year_growth,
    piotroski_score,
    return_on_assets,
    return_on_equity,
    revenue_compound_annual_growth_rate_3year,
    revenue_year_over_year_growth,
)
from mystock.indicators.l2a.piotroski_score import F_SCORE_ITEM_CODES, ITEM_DEFINITIONS
from mystock.indicators.l2b import (
    price_to_book_ratio,
    price_to_cash_flow_ratio,
    price_to_earnings_ratio,
    price_to_sales_ratio,
)
from mystock.indicators.models import IndicatorDefinition
from mystock.indicators.terms import FORMULA_SET_VERSION, RatioDefinition

# Catalog A (profitability, stability, turnover): annual basis, unit "ratio".
CATALOG_A: Final[tuple[RatioDefinition, ...]] = (
    return_on_equity.DEFINITION,
    return_on_assets.DEFINITION,
    operating_profit_margin.DEFINITION,
    net_profit_margin.DEFINITION,
    gross_profit_margin.DEFINITION,
    debt_to_equity_ratio.DEFINITION,
    current_ratio.DEFINITION,
    interest_coverage_ratio.DEFINITION,
    asset_turnover_ratio.DEFINITION,
)

CATALOG_A_CODES: Final[tuple[str, ...]] = tuple(d.code for d in CATALOG_A)

# Catalog B (growth, cash flow, valuation, Piotroski F-score). Same annual
# basis, purity, and missing-never-zero rules as catalog A.
CATALOG_B: Final[tuple[IndicatorDefinition, ...]] = (
    # 성장: 전년 동기(annual) 대비 증가율 + 매출 3년 CAGR
    revenue_year_over_year_growth.DEFINITION,
    operating_profit_year_over_year_growth.DEFINITION,
    net_income_year_over_year_growth.DEFINITION,
    revenue_compound_annual_growth_rate_3year.DEFINITION,
    # 현금: 영업CF 수준, FCF, 영업CF/당기순이익
    operating_cash_flow.DEFINITION,
    free_cash_flow.DEFINITION,
    operating_cash_flow_to_net_income.DEFINITION,
    # 가치(현재 시점만): 최신 시총 / 최근 annual (순이익|자본|매출|영업CF)
    price_to_earnings_ratio.DEFINITION,
    price_to_book_ratio.DEFINITION,
    price_to_sales_ratio.DEFINITION,
    price_to_cash_flow_ratio.DEFINITION,
    # Piotroski 8개 항목(항목별 근거 보존) + 종합 점수
    *ITEM_DEFINITIONS,
    piotroski_score.DEFINITION,
)

CATALOG_B_CODES: Final[tuple[str, ...]] = tuple(d.code for d in CATALOG_B)

ALL_DEFINITIONS: Final[tuple[IndicatorDefinition, ...]] = (*CATALOG_A, *CATALOG_B)

# The 21 per-indicator modules (17 l2a + 4 l2b); the catalog definitions above
# are assembled from these. Piotroski's module contributes 9 catalog entries
# (8 items + the aggregate score) while remaining ONE module.
MODULE_DEFINITIONS: Final[tuple[IndicatorDefinition, ...]] = (
    *CATALOG_A,
    revenue_year_over_year_growth.DEFINITION,
    operating_profit_year_over_year_growth.DEFINITION,
    net_income_year_over_year_growth.DEFINITION,
    revenue_compound_annual_growth_rate_3year.DEFINITION,
    operating_cash_flow.DEFINITION,
    free_cash_flow.DEFINITION,
    operating_cash_flow_to_net_income.DEFINITION,
    piotroski_score.DEFINITION,
    price_to_earnings_ratio.DEFINITION,
    price_to_book_ratio.DEFINITION,
    price_to_sales_ratio.DEFINITION,
    price_to_cash_flow_ratio.DEFINITION,
)

# Valuation indicators are the only market-data consumers and are published
# per security; everything else is published per corporation.
VALUATION_CODES: Final[frozenset[str]] = frozenset(
    d.code for d in ALL_DEFINITIONS if d.layer == "market"
)

__all__ = [
    "ALL_DEFINITIONS",
    "CATALOG_A",
    "CATALOG_A_CODES",
    "CATALOG_B",
    "CATALOG_B_CODES",
    "FORMULA_SET_VERSION",
    "F_SCORE_ITEM_CODES",
    "MODULE_DEFINITIONS",
    "VALUATION_CODES",
]
