"""Pure year-over-year growth formulas over explicit typed quantities."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from mystock.domain.amounts import Quantity
from mystock.l2a.formulas._core import FormulaResult

_PERCENT_UNIT = "%"
_RATIO_QUANTUM = Decimal("0.01")


def _yoy_growth(*, current: Quantity, prior: Quantity) -> FormulaResult:
    """Common helper: (current - prior) / |prior| * 100."""
    if not isinstance(current, Quantity) or not isinstance(prior, Quantity):
        raise TypeError("formula inputs must be Quantity instances")
    if current.unit != prior.unit:
        return FormulaResult(None, _PERCENT_UNIT, "invalid_input", "unit_mismatch")
    if current.value is None or prior.value is None:
        return FormulaResult(None, _PERCENT_UNIT, "missing", "missing_input")
    if prior.value == 0:
        return FormulaResult(None, _PERCENT_UNIT, "not_applicable", "zero_prior")
    value = ((current.value - prior.value) / abs(prior.value) * 100).quantize(
        _RATIO_QUANTUM, rounding=ROUND_HALF_UP
    )
    return FormulaResult(value, _PERCENT_UNIT, "ok")


def calculate_revenue_yoy_growth(
    *, revenue: Quantity, prior_revenue: Quantity
) -> FormulaResult:
    """Return year-over-year revenue growth rate as display-scale percentage."""
    return _yoy_growth(current=revenue, prior=prior_revenue)


def calculate_operating_profit_yoy_growth(
    *, operating_profit: Quantity, prior_operating_profit: Quantity
) -> FormulaResult:
    """Return year-over-year operating profit growth rate as display-scale percentage."""
    return _yoy_growth(current=operating_profit, prior=prior_operating_profit)


def calculate_net_income_yoy_growth(
    *, net_income_parent: Quantity, prior_net_income_parent: Quantity
) -> FormulaResult:
    """Return year-over-year parent net income growth rate as display-scale percentage."""
    return _yoy_growth(current=net_income_parent, prior=prior_net_income_parent)
