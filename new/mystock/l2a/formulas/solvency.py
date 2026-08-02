"""Pure solvency formulas over explicit typed quantities."""

from __future__ import annotations

from mystock.domain.amounts import Quantity
from mystock.l2a.formulas._core import FormulaResult, percentage_ratio


def calculate_debt_to_equity_ratio(
    *, total_liabilities: Quantity, total_equity: Quantity
) -> FormulaResult:
    """Return display-scale liabilities divided by ending equity."""
    return percentage_ratio(numerator=total_liabilities, denominator=total_equity)
