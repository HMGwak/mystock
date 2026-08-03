"""Pure profitability formulas over explicit typed quantities."""

from __future__ import annotations

from mystock.domain.amounts import Quantity
from mystock.l2a.formulas._core import FormulaResult, percentage_ratio


def calculate_operating_profit_margin(
    *, operating_profit: Quantity, revenue: Quantity
) -> FormulaResult:
    """Return display-scale operating profit margin."""
    return percentage_ratio(numerator=operating_profit, denominator=revenue)


def calculate_return_on_ending_equity(
    *, net_income_parent: Quantity, total_equity: Quantity
) -> FormulaResult:
    """Return parent income divided by ending total equity."""
    return percentage_ratio(numerator=net_income_parent, denominator=total_equity)
