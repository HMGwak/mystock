"""Indicator catalog assembly: explicit static imports of the 21 modules.

ONE formula set: every DEFINITION shares FORMULA_SET_VERSION "1" and the
annual basis; catalogs A and B are published together per l2_compute_run. NO
dynamic file scanning or importlib anywhere - the list below IS the catalog.

L2a: first-order indicators from L1b (statements/* financial + price/* valuation).
L2b: second-order / non-L1b indicators (none in v1).
"""

from typing import Final

from mystock.compute.context import IndicatorDefinition
from mystock.compute.definitions import RatioDefinition, ValuationDefinition
from mystock.compute.l2a.formula.price.valuation import (
    price_to_book_ratio,
    price_to_cash_flow_ratio,
    price_to_earnings_ratio,
    price_to_sales_ratio,
)
from mystock.compute.l2a.formula.statements.cash_flow import (
    free_cash_flow,
    operating_cash_flow,
    operating_cash_flow_to_net_income,
)
from mystock.compute.l2a.formula.statements.efficiency import asset_turnover_ratio
from mystock.compute.l2a.formula.statements.growth import (
    net_income_year_over_year_growth,
    operating_profit_year_over_year_growth,
    revenue_compound_annual_growth_rate_3year,
    revenue_year_over_year_growth,
)
from mystock.compute.l2a.formula.statements.profitability import (
    gross_profit_margin,
    net_profit_margin,
    operating_profit_margin,
    return_on_assets,
    return_on_equity,
)
from mystock.compute.l2a.formula.statements.quality import piotroski_score
from mystock.compute.l2a.formula.statements.quality.piotroski_score import (
    F_SCORE_ITEM_CODES,
    ITEM_DEFINITIONS,
)
from mystock.compute.l2a.formula.statements.solvency import (
    current_ratio,
    debt_to_equity_ratio,
    interest_coverage_ratio,
)
from mystock.compute.terms import FORMULA_SET_VERSION

# Catalog A (profitability, solvency, efficiency): annual basis, unit "ratio".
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

# Catalog B (growth, cash flow, valuation, Piotroski F-score).
CATALOG_B: Final[tuple[IndicatorDefinition, ...]] = (
    revenue_year_over_year_growth.DEFINITION,
    operating_profit_year_over_year_growth.DEFINITION,
    net_income_year_over_year_growth.DEFINITION,
    revenue_compound_annual_growth_rate_3year.DEFINITION,
    operating_cash_flow.DEFINITION,
    free_cash_flow.DEFINITION,
    operating_cash_flow_to_net_income.DEFINITION,
    price_to_earnings_ratio.DEFINITION,
    price_to_book_ratio.DEFINITION,
    price_to_sales_ratio.DEFINITION,
    price_to_cash_flow_ratio.DEFINITION,
    *ITEM_DEFINITIONS,
    piotroski_score.DEFINITION,
)

CATALOG_B_CODES: Final[tuple[str, ...]] = tuple(d.code for d in CATALOG_B)

ALL_DEFINITIONS: Final[tuple[IndicatorDefinition, ...]] = (*CATALOG_A, *CATALOG_B)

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

# Valuation: L1b price_daily marcap consumers; published per security.
VALUATION_CODES: Final[frozenset[str]] = frozenset(
    d.code for d in ALL_DEFINITIONS if isinstance(d, ValuationDefinition)
)

L2A_CODES: Final[frozenset[str]] = frozenset(
    d.code for d in ALL_DEFINITIONS if d.layer == "l2a"
)
L2B_CODES: Final[frozenset[str]] = frozenset(
    d.code for d in ALL_DEFINITIONS if d.layer == "l2b"
)

__all__ = [
    "ALL_DEFINITIONS",
    "CATALOG_A",
    "CATALOG_A_CODES",
    "CATALOG_B",
    "CATALOG_B_CODES",
    "FORMULA_SET_VERSION",
    "F_SCORE_ITEM_CODES",
    "L2A_CODES",
    "L2B_CODES",
    "MODULE_DEFINITIONS",
    "VALUATION_CODES",
]
