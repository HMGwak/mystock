"""Pure shared mechanics for registered typed formulas."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from mystock.domain.amounts import Quantity, canonical_decimal

FormulaStatus = Literal["ok", "missing", "not_applicable", "invalid_input"]

_PERCENT_UNIT = "%"
_PERCENT_QUANTUM = Decimal("0.01")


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
        _PERCENT_QUANTUM,
        rounding=ROUND_HALF_UP,
    )
    return FormulaResult(value, _PERCENT_UNIT, "ok")
