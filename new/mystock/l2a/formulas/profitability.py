"""Pure profitability formula functions used by the B-stage probe."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from mystock.domain.amounts import parse_amount

type FormulaStatus = Literal["ok", "missing", "not_applicable", "invalid_input"]
type FormulaOutcome = tuple[Decimal | None, FormulaStatus, str | None]


def _ratio(*, numerator: object, denominator: object) -> FormulaOutcome:
    """Divide two explicit numeric inputs without selecting or transforming them."""
    try:
        left = parse_amount(numerator)  # type: ignore[arg-type]
        right = parse_amount(denominator)  # type: ignore[arg-type]
    except ValueError:
        return None, "invalid_input", "invalid_amount"
    if right == 0:
        return None, "missing", "zero_denominator"
    if right < 0:
        return None, "invalid_input", "negative_denominator"
    return left / right, "ok", None


def calculate_operating_profit_margin(
    *, operating_profit: int | str | Decimal, revenue: int | str | Decimal
) -> FormulaOutcome:
    """Return operating profit divided by revenue for one already-aligned period."""
    return _ratio(numerator=operating_profit, denominator=revenue)


def calculate_return_on_equity(
    *, net_income_parent: int | str | Decimal, total_equity: int | str | Decimal
) -> FormulaOutcome:
    """Return annual parent-attributable income divided by current total equity."""
    return _ratio(numerator=net_income_parent, denominator=total_equity)
