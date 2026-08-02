from datetime import date, datetime
from decimal import Decimal

import pytest

from mystock.domain.amounts import parse_amount


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1234, Decimal("1234")),
        (Decimal("12.50"), Decimal("12.50")),
        ("1,234.50", Decimal("1234.50")),
        ("(1,234)", Decimal("-1234")),
    ],
)
def test_parse_amount_accepts_supported_values(value: object, expected: Decimal) -> None:
    assert parse_amount(value) == expected


@pytest.mark.parametrize(
    "value",
    [None, "", "   ", True, False, 1.25, float("nan"), float("inf"), Decimal("NaN")],
)
def test_parse_amount_rejects_invalid_values(value: object) -> None:
    with pytest.raises(ValueError, match="invalid amount"):
        parse_amount(value)  # type: ignore[arg-type]


@pytest.mark.parametrize("value", [date(2025, 1, 1), datetime(2025, 1, 1)])
def test_parse_amount_rejects_dates(value: date | datetime) -> None:
    with pytest.raises(ValueError, match="date/datetime"):
        parse_amount(value)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "value", ["1,2x", "abc", "(1,234", "-", "1e3", "1_234"]
)
def test_parse_amount_rejects_non_numeric_text(value: str) -> None:
    with pytest.raises(ValueError, match="invalid amount"):
        parse_amount(value)
