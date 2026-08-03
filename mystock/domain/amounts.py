"""Strict parsing for numeric financial amounts."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

_AMOUNT_RE = re.compile(r"^[+-]?\d+(\.\d+)?$")


def _invalid(value: object, reason: str) -> ValueError:
    return ValueError(f"invalid amount ({reason}): {value!r}")


def parse_amount(value: int | str | Decimal) -> Decimal:
    """Parse an integer, Decimal, or numeric string as a finite Decimal.

    Commas are ignored and parenthesized values are treated as negative.
    Floating-point values and date-like values are deliberately not coerced.
    """
    if value is None:
        raise _invalid(value, "None is not allowed")
    if isinstance(value, bool):
        raise _invalid(value, "bool is not allowed")
    if isinstance(value, float):
        raise _invalid(value, "float is not allowed")
    if isinstance(value, (date, datetime)):
        raise _invalid(value, "date/datetime is not allowed")

    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise _invalid(value, "NaN and Infinity are not allowed")
        return value
    if not isinstance(value, str):
        raise _invalid(value, "expected int, str, or Decimal")

    text = value.strip().replace(",", "")
    if not text:
        raise _invalid(value, "empty text is not allowed")
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    if _AMOUNT_RE.fullmatch(text) is None:
        raise _invalid(value, "not a numeric string")
    try:
        number = Decimal(text)
    except InvalidOperation:
        raise _invalid(value, "not a numeric string") from None
    if not number.is_finite():
        raise _invalid(value, "NaN and Infinity are not allowed")
    return number


def canonical_decimal(value: int | str | Decimal) -> str:
    """Return a stable, non-exponential decimal representation."""
    number = parse_amount(value)
    if number == 0:
        return "0"
    return format(number.normalize(), "f")


@dataclass(frozen=True, slots=True)
class Quantity:
    """A numeric input together with its explicit unit or currency."""

    value: Decimal | None
    unit: str

    def __post_init__(self) -> None:
        if not self.unit:
            raise ValueError("quantity unit must not be empty")
        if self.value is not None:
            object.__setattr__(self, "value", parse_amount(self.value))

    @property
    def value_text(self) -> str | None:
        return None if self.value is None else canonical_decimal(self.value)

    def to_json(self) -> dict[str, str | None]:
        """Return the canonical JSON-ready quantity object."""
        return {"value": self.value_text, "unit": self.unit}

    def to_json_text(self) -> str:
        """Return compact canonical JSON text."""
        return json.dumps(
            self.to_json(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
