"""Pure solvency formulas over explicit typed quantities."""

from __future__ import annotations

from mystock.domain.amounts import Quantity
from mystock.l2a.formulas._core import (
    FormulaResult,
    multiple_ratio,
    percentage_ratio,
    sum_quantities,
)


def calculate_debt_to_equity_ratio(
    *, total_liabilities: Quantity, total_equity: Quantity
) -> FormulaResult:
    """Return display-scale liabilities divided by ending equity."""
    return percentage_ratio(numerator=total_liabilities, denominator=total_equity)


def calculate_current_ratio(
    *, current_assets: Quantity, current_liabilities: Quantity
) -> FormulaResult:
    """Return display-scale current assets divided by current liabilities."""
    return percentage_ratio(
        numerator=current_assets, denominator=current_liabilities
    )


def calculate_quick_ratio(
    *,
    current_assets: Quantity,
    inventories: Quantity,
    current_liabilities: Quantity,
) -> FormulaResult:
    """Return display-scale (current assets - inventories) over current liabilities."""
    if not isinstance(current_assets, Quantity) or not isinstance(
        inventories, Quantity
    ):
        raise TypeError("formula inputs must be Quantity instances")
    quick_assets = Quantity(
        value=(
            current_assets.value - inventories.value
            if current_assets.value is not None and inventories.value is not None
            else None
        ),
        unit=current_assets.unit,
    )
    return percentage_ratio(numerator=quick_assets, denominator=current_liabilities)


def calculate_equity_ratio(
    *, total_equity: Quantity, total_assets: Quantity
) -> FormulaResult:
    """Return display-scale total equity divided by total assets."""
    return percentage_ratio(numerator=total_equity, denominator=total_assets)


def calculate_cash_ratio(
    *, cash_end: Quantity, current_liabilities: Quantity
) -> FormulaResult:
    """Return display-scale ending cash divided by current liabilities."""
    return percentage_ratio(numerator=cash_end, denominator=current_liabilities)


def calculate_current_liabilities_ratio(
    *, current_liabilities: Quantity, total_liabilities: Quantity
) -> FormulaResult:
    """Return display-scale current liabilities divided by total liabilities."""
    return percentage_ratio(
        numerator=current_liabilities, denominator=total_liabilities
    )


def calculate_interest_coverage_ratio(
    *, operating_profit: Quantity, finance_costs: Quantity
) -> FormulaResult:
    """Return operating profit divided by finance costs as a multiple."""
    return multiple_ratio(numerator=operating_profit, denominator=finance_costs)


def calculate_borrowings_to_assets(
    *,
    short_term_borrowings: Quantity,
    current_long_term_borrowings: Quantity,
    current_bonds: Quantity,
    long_term_borrowings: Quantity,
    bonds_payable: Quantity,
    total_assets: Quantity,
) -> FormulaResult:
    """Return display-scale interest-bearing debt divided by total assets."""
    borrowings = sum_quantities(
        short_term_borrowings,
        current_long_term_borrowings,
        current_bonds,
        long_term_borrowings,
        bonds_payable,
    )
    return percentage_ratio(numerator=borrowings, denominator=total_assets)

