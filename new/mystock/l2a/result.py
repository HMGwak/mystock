"""Typed calculation results and canonical numeric serialization."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from mystock.domain.amounts import parse_amount

CalculationStatus = Literal["ok", "missing", "not_applicable", "invalid_input"]


def canonical_decimal(value: object) -> str:
    """Return the stable text representation used by the L2 schema."""
    number = parse_amount(value)  # type: ignore[arg-type]
    if number == 0:
        return "0"
    return format(number.normalize(), "f")


@dataclass(frozen=True)
class CalculationResult:
    indicator_code: str
    corp_code: str
    bsns_year: str
    reprt_code: str
    basis: Literal["annual", "quarter"]
    value: Decimal | None
    status: CalculationStatus
    reason_code: str | None = None

    def __post_init__(self) -> None:
        if self.status == "ok" and self.value is None:
            raise ValueError("ok calculation requires a value")
        if self.status != "ok" and self.value is not None:
            raise ValueError("non-ok calculation cannot carry a value")
        if self.value is not None:
            object.__setattr__(self, "value", parse_amount(self.value))

    @property
    def value_text(self) -> str | None:
        return None if self.value is None else canonical_decimal(self.value)
