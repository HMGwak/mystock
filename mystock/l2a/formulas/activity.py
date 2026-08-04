"""Pure activity formulas over explicit typed quantities."""

from __future__ import annotations

from mystock.domain.amounts import Quantity
from mystock.l2a.formulas._core import FormulaResult, multiple_ratio


def calculate_total_asset_turnover(
    *, revenue: Quantity, total_assets: Quantity
) -> FormulaResult:
    """Return revenue divided by ending total assets as a multiple."""
    return multiple_ratio(numerator=revenue, denominator=total_assets)


def calculate_inventory_turnover(
    *, cost_of_sales: Quantity, inventories: Quantity
) -> FormulaResult:
    """Return cost of sales divided by ending inventories as a multiple."""
    return multiple_ratio(numerator=cost_of_sales, denominator=inventories)


def calculate_receivables_turnover(
    *, revenue: Quantity, trade_receivables: Quantity
) -> FormulaResult:
    """Return revenue divided by ending trade receivables as a multiple."""
    return multiple_ratio(numerator=revenue, denominator=trade_receivables)
