"""Pure profitability formulas over explicit typed quantities."""

from __future__ import annotations

from decimal import Decimal

from mystock.domain.amounts import Quantity
from mystock.l2a.formulas._core import (
    _PERCENT_UNIT,
    FormulaResult,
    percentage_ratio,
    sum_quantities,
)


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


def calculate_gross_profit_margin(
    *, gross_profit: Quantity, revenue: Quantity
) -> FormulaResult:
    """Return display-scale gross profit divided by revenue."""
    return percentage_ratio(numerator=gross_profit, denominator=revenue)


def calculate_net_profit_margin(
    *, net_income_parent: Quantity, revenue: Quantity
) -> FormulaResult:
    """Return display-scale parent net income divided by revenue."""
    return percentage_ratio(numerator=net_income_parent, denominator=revenue)


def calculate_return_on_ending_assets(
    *, net_income_parent: Quantity, total_assets: Quantity
) -> FormulaResult:
    """Return parent income divided by ending total assets."""
    return percentage_ratio(numerator=net_income_parent, denominator=total_assets)


def calculate_cost_of_sales_ratio(
    *, cost_of_sales: Quantity, revenue: Quantity
) -> FormulaResult:
    """Return display-scale cost of sales divided by revenue."""
    return percentage_ratio(numerator=cost_of_sales, denominator=revenue)


def calculate_sga_ratio(*, sga: Quantity, revenue: Quantity) -> FormulaResult:
    """Return display-scale selling and admin expense divided by revenue."""
    return percentage_ratio(numerator=sga, denominator=revenue)


def calculate_total_cost_ratio(
    *, cost_of_sales: Quantity, sga: Quantity, revenue: Quantity
) -> FormulaResult:
    """Return display-scale (cost of sales + sga) over revenue."""
    if not isinstance(cost_of_sales, Quantity) or not isinstance(sga, Quantity):
        raise TypeError("formula inputs must be Quantity instances")
    total_cost = Quantity(
        value=(
            cost_of_sales.value + sga.value
            if cost_of_sales.value is not None and sga.value is not None
            else None
        ),
        unit=cost_of_sales.unit,
    )
    return percentage_ratio(numerator=total_cost, denominator=revenue)


def calculate_sga_to_gross_profit(
    *, sga: Quantity, gross_profit: Quantity
) -> FormulaResult:
    """Return display-scale selling and admin expense divided by gross profit."""
    return percentage_ratio(numerator=sga, denominator=gross_profit)


def calculate_return_on_average_equity(
    *,
    net_income_parent: Quantity,
    total_equity: Quantity,
    prior_total_equity: Quantity,
) -> FormulaResult:
    """Return parent income divided by average of ending and prior equity."""
    if not isinstance(total_equity, Quantity) or not isinstance(
        prior_total_equity, Quantity
    ):
        raise TypeError("formula inputs must be Quantity instances")
    average = Quantity(
        value=(
            (total_equity.value + prior_total_equity.value) / 2
            if total_equity.value is not None and prior_total_equity.value is not None
            else None
        ),
        unit=total_equity.unit,
    )
    return percentage_ratio(numerator=net_income_parent, denominator=average)


def calculate_return_on_average_assets(
    *,
    net_income_parent: Quantity,
    total_assets: Quantity,
    prior_total_assets: Quantity,
) -> FormulaResult:
    """Return parent income divided by average of ending and prior assets."""
    if not isinstance(total_assets, Quantity) or not isinstance(
        prior_total_assets, Quantity
    ):
        raise TypeError("formula inputs must be Quantity instances")
    average = Quantity(
        value=(
            (total_assets.value + prior_total_assets.value) / 2
            if total_assets.value is not None and prior_total_assets.value is not None
            else None
        ),
        unit=total_assets.unit,
    )
    return percentage_ratio(numerator=net_income_parent, denominator=average)


def calculate_return_on_invested_capital(
    *,
    operating_profit: Quantity,
    income_tax_expense: Quantity,
    profit_before_tax: Quantity,
    short_term_borrowings: Quantity,
    current_long_term_borrowings: Quantity,
    current_bonds: Quantity,
    long_term_borrowings: Quantity,
    bonds_payable: Quantity,
    total_equity: Quantity,
    prior_short_term_borrowings: Quantity,
    prior_current_long_term_borrowings: Quantity,
    prior_current_bonds: Quantity,
    prior_long_term_borrowings: Quantity,
    prior_bonds_payable: Quantity,
    prior_total_equity: Quantity,
) -> FormulaResult:
    """Return NOPAT divided by average invested capital."""
    if not all(
        isinstance(q, Quantity)
        for q in (
            operating_profit,
            income_tax_expense,
            profit_before_tax,
            total_equity,
            prior_total_equity,
        )
    ):
        raise TypeError("formula inputs must be Quantity instances")
    if operating_profit.value is None:
        return FormulaResult(None, _PERCENT_UNIT, "missing", "missing_input")
    if profit_before_tax.value is not None and profit_before_tax.value > 0:
        if income_tax_expense.value is None:
            return FormulaResult(None, _PERCENT_UNIT, "missing", "missing_input")
        tax_rate = income_tax_expense.value / profit_before_tax.value
        tax_rate = max(Decimal("0"), min(Decimal("1"), tax_rate))
    else:
        tax_rate = Decimal("0")
    nopat = operating_profit.value * (Decimal("1") - tax_rate)
    current_borrowings = sum_quantities(
        short_term_borrowings,
        current_long_term_borrowings,
        current_bonds,
        long_term_borrowings,
        bonds_payable,
    )
    prior_borrowings = sum_quantities(
        prior_short_term_borrowings,
        prior_current_long_term_borrowings,
        prior_current_bonds,
        prior_long_term_borrowings,
        prior_bonds_payable,
    )
    if total_equity.value is None or prior_total_equity.value is None:
        return FormulaResult(None, _PERCENT_UNIT, "missing", "missing_input")
    current_invested = (current_borrowings.value or Decimal("0")) + total_equity.value
    prior_invested = (prior_borrowings.value or Decimal("0")) + prior_total_equity.value
    average_invested = (current_invested + prior_invested) / Decimal("2")
    return percentage_ratio(
        numerator=Quantity(nopat, operating_profit.unit),
        denominator=Quantity(average_invested, total_equity.unit),
    )

