"""Pure shared mechanics for registered typed formulas."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from mystock.domain.amounts import Quantity, canonical_decimal

FormulaStatus = Literal["ok", "missing", "not_applicable", "invalid_input"]

_PERCENT_UNIT = "%"
_MULTIPLE_UNIT = "x"
_RATIO_QUANTUM = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class FormulaResult:
    """Final value, unit, status, and reason returned by one pure formula."""

    value: Decimal | None
    unit: str
    status: FormulaStatus
    reason_code: str | None = None

    def __post_init__(self) -> None:
        if self.status == "ok" and self.value is None:
            raise ValueError("ok formula result requires a value")
        if self.status != "ok" and self.value is not None:
            raise ValueError("unavailable formula result cannot carry a value")

    @property
    def value_text(self) -> str | None:
        return None if self.value is None else canonical_decimal(self.value)


def percentage_ratio(*, numerator: Quantity, denominator: Quantity) -> FormulaResult:
    """Calculate a two-input display-scale percentage."""
    if not isinstance(numerator, Quantity) or not isinstance(denominator, Quantity):
        raise TypeError("formula inputs must be Quantity instances")
    if numerator.unit != denominator.unit:
        return FormulaResult(None, _PERCENT_UNIT, "invalid_input", "unit_mismatch")
    if numerator.value is None or denominator.value is None:
        return FormulaResult(None, _PERCENT_UNIT, "missing", "missing_input")
    if denominator.value == 0:
        return FormulaResult(
            None,
            _PERCENT_UNIT,
            "not_applicable",
            "zero_denominator",
        )
    if denominator.value < 0:
        return FormulaResult(
            None,
            _PERCENT_UNIT,
            "invalid_input",
            "negative_denominator",
        )
    value = (numerator.value * 100 / denominator.value).quantize(
        _RATIO_QUANTUM,
        rounding=ROUND_HALF_UP,
    )
    return FormulaResult(value, _PERCENT_UNIT, "ok")


def multiple_ratio(*, numerator: Quantity, denominator: Quantity) -> FormulaResult:
    """Calculate a two-input display-scale multiple (unit x)."""
    if not isinstance(numerator, Quantity) or not isinstance(denominator, Quantity):
        raise TypeError("formula inputs must be Quantity instances")
    if numerator.unit != denominator.unit:
        return FormulaResult(None, _MULTIPLE_UNIT, "invalid_input", "unit_mismatch")
    if numerator.value is None or denominator.value is None:
        return FormulaResult(None, _MULTIPLE_UNIT, "missing", "missing_input")
    if denominator.value <= 0:
        return FormulaResult(
            None,
            _MULTIPLE_UNIT,
            "not_applicable",
            "non_positive_denominator",
        )
    value = (numerator.value / denominator.value).quantize(
        _RATIO_QUANTUM,
        rounding=ROUND_HALF_UP,
    )
    return FormulaResult(value, _MULTIPLE_UNIT, "ok")


def amount_difference(*, minuend: Quantity, subtrahend: Quantity) -> FormulaResult:
    """Subtract two same-unit amounts, keeping the input currency unit."""
    if not isinstance(minuend, Quantity) or not isinstance(subtrahend, Quantity):
        raise TypeError("formula inputs must be Quantity instances")
    if minuend.unit != subtrahend.unit:
        return FormulaResult(None, minuend.unit, "invalid_input", "unit_mismatch")
    if minuend.value is None or subtrahend.value is None:
        return FormulaResult(None, minuend.unit, "missing", "missing_input")
    return FormulaResult(minuend.value - subtrahend.value, minuend.unit, "ok")


def sum_quantities(*quantities: Quantity) -> Quantity:
    """Sum same-unit quantities, treating absent lines as zero balance.

    Returns a None value only when every component is None.
    """
    if not quantities or not all(isinstance(q, Quantity) for q in quantities):
        raise TypeError("sum inputs must be Quantity instances")
    unit = quantities[0].unit
    if any(q.unit != unit for q in quantities):
        raise ValueError("sum inputs must share one unit")
    values = [q.value for q in quantities]
    present = [v for v in values if v is not None]
    total = sum(present) if present else None
    return Quantity(value=total, unit=unit)

