"""Pure cash-flow formulas over explicit typed quantities."""

from __future__ import annotations

from mystock.domain.amounts import Quantity
from mystock.l2a.formulas._core import (
    FormulaResult,
    amount_difference,
    multiple_ratio,
    percentage_ratio,
    sum_quantities,
)


def calculate_cfo_margin(*, cfo: Quantity, revenue: Quantity) -> FormulaResult:
    """Return display-scale operating cash flow divided by revenue."""
    return percentage_ratio(numerator=cfo, denominator=revenue)


def calculate_capex_ratio(*, capex: Quantity, revenue: Quantity) -> FormulaResult:
    """Return display-scale capex divided by revenue."""
    return percentage_ratio(numerator=capex, denominator=revenue)


def calculate_fcf_margin(
    *, cfo: Quantity, capex: Quantity, revenue: Quantity
) -> FormulaResult:
    """Return display-scale (cfo - capex) divided by revenue."""
    if not isinstance(cfo, Quantity) or not isinstance(capex, Quantity):
        raise TypeError("formula inputs must be Quantity instances")
    fcf = Quantity(
        value=(
            cfo.value - capex.value
            if cfo.value is not None and capex.value is not None
            else None
        ),
        unit=cfo.unit,
    )
    return percentage_ratio(numerator=fcf, denominator=revenue)


def calculate_cfo_to_debt_ratio(
    *, cfo: Quantity, total_liabilities: Quantity
) -> FormulaResult:
    """Return display-scale operating cash flow divided by total liabilities."""
    return percentage_ratio(numerator=cfo, denominator=total_liabilities)


def calculate_free_cash_flow(*, cfo: Quantity, capex: Quantity) -> FormulaResult:
    """Return operating cash flow minus capex in the input currency."""
    return amount_difference(minuend=cfo, subtrahend=capex)


def calculate_flow_cash_coverage(
    *,
    cfo: Quantity,
    short_term_borrowings: Quantity,
    current_long_term_borrowings: Quantity,
    current_bonds: Quantity,
) -> FormulaResult:
    """Return operating cash flow divided by short-term debt as a multiple."""
    short_term_debt = sum_quantities(
        short_term_borrowings, current_long_term_borrowings, current_bonds
    )
    return multiple_ratio(numerator=cfo, denominator=short_term_debt)


def calculate_stock_cash_coverage(
    *,
    cash_and_equivalents: Quantity,
    short_term_financial_assets: Quantity,
    short_term_borrowings: Quantity,
    current_long_term_borrowings: Quantity,
    current_bonds: Quantity,
) -> FormulaResult:
    """Return liquid assets divided by short-term debt as a multiple."""
    liquid_assets = sum_quantities(cash_and_equivalents, short_term_financial_assets)
    short_term_debt = sum_quantities(
        short_term_borrowings, current_long_term_borrowings, current_bonds
    )
    return multiple_ratio(numerator=liquid_assets, denominator=short_term_debt)

