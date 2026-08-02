"""Pure solvency formula functions used by the B-stage probe."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from mystock.domain.amounts import parse_amount

type FormulaStatus = Literal["ok", "missing", "not_applicable", "invalid_input"]
type FormulaOutcome = tuple[Decimal | None, FormulaStatus, str | None]


def calculate_debt_to_equity_ratio(
    *, total_liabilities: int | str | Decimal, total_equity: int | str | Decimal
) -> FormulaOutcome:
    """Return liabilities divided by equity from explicit, already-eligible inputs."""
    try:
        liabilities = parse_amount(total_liabilities)
        equity = parse_amount(total_equity)
    except ValueError:
        return None, "invalid_input", "invalid_amount"
    if equity == 0:
        return None, "missing", "zero_denominator"
    if equity < 0:
        return None, "invalid_input", "negative_denominator"
    return liabilities / equity, "ok", None
