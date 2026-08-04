"""Unit tests for year-over-year growth formulas (growth.py)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from mystock.domain.amounts import Quantity
from mystock.l2a.formulas.growth import (
    calculate_net_income_yoy_growth,
    calculate_operating_profit_yoy_growth,
    calculate_revenue_yoy_growth,
)


def _q(value: str | None, unit: str = "KRW") -> Quantity:
    return Quantity(None if value is None else Decimal(value), unit)


# ---------------------------------------------------------------------------
# Parametrize all three growth formulas with the same contract tests
# ---------------------------------------------------------------------------

_GROWTH_CASES = [
    pytest.param(
        calculate_revenue_yoy_growth,
        "revenue",
        "prior_revenue",
        id="RGRW",
    ),
    pytest.param(
        calculate_operating_profit_yoy_growth,
        "operating_profit",
        "prior_operating_profit",
        id="OPGW",
    ),
    pytest.param(
        calculate_net_income_yoy_growth,
        "net_income_parent",
        "prior_net_income_parent",
        id="NIGW",
    ),
]


@pytest.mark.parametrize(("formula", "current_name", "prior_name"), _GROWTH_CASES)
def test_positive_growth(formula, current_name, prior_name) -> None:
    """110 vs 100 → +10.00%."""
    result = formula(**{current_name: _q("110"), prior_name: _q("100")})

    assert result.value == Decimal("10.00")
    assert result.unit == "%"
    assert result.status == "ok"
    assert result.reason_code is None


@pytest.mark.parametrize(("formula", "current_name", "prior_name"), _GROWTH_CASES)
def test_negative_growth(formula, current_name, prior_name) -> None:
    """80 vs 100 → -20.00%."""
    result = formula(**{current_name: _q("80"), prior_name: _q("100")})

    assert result.value == Decimal("-20.00")
    assert result.unit == "%"
    assert result.status == "ok"


@pytest.mark.parametrize(("formula", "current_name", "prior_name"), _GROWTH_CASES)
def test_sign_reversal_positive_to_negative(formula, current_name, prior_name) -> None:
    """Profit turns from +50 to -30 → -160.00% (sign flip)."""
    result = formula(**{current_name: _q("-30"), prior_name: _q("50")})

    assert result.value == Decimal("-160.00")
    assert result.status == "ok"


@pytest.mark.parametrize(("formula", "current_name", "prior_name"), _GROWTH_CASES)
def test_sign_reversal_negative_to_positive(formula, current_name, prior_name) -> None:
    """Recovery from -50 to +50 → +200.00% (denominator is |prior|=-50→50)."""
    result = formula(**{current_name: _q("50"), prior_name: _q("-50")})

    assert result.value == Decimal("200.00")
    assert result.status == "ok"


@pytest.mark.parametrize(("formula", "current_name", "prior_name"), _GROWTH_CASES)
def test_prior_none_returns_missing(formula, current_name, prior_name) -> None:
    result = formula(**{current_name: _q("100"), prior_name: _q(None)})

    assert result.value is None
    assert result.status == "missing"
    assert result.reason_code == "missing_input"


@pytest.mark.parametrize(("formula", "current_name", "prior_name"), _GROWTH_CASES)
def test_current_none_returns_missing(formula, current_name, prior_name) -> None:
    result = formula(**{current_name: _q(None), prior_name: _q("100")})

    assert result.value is None
    assert result.status == "missing"
    assert result.reason_code == "missing_input"


@pytest.mark.parametrize(("formula", "current_name", "prior_name"), _GROWTH_CASES)
def test_prior_zero_returns_not_applicable(formula, current_name, prior_name) -> None:
    result = formula(**{current_name: _q("100"), prior_name: _q("0")})

    assert result.value is None
    assert result.status == "not_applicable"
    assert result.reason_code == "zero_prior"


@pytest.mark.parametrize(("formula", "current_name", "prior_name"), _GROWTH_CASES)
def test_negative_prior_uses_absolute_value_as_denominator(
    formula, current_name, prior_name
) -> None:
    """(-30 - (-100)) / |-100| * 100 = 70.00%  (not -70.00%)."""
    result = formula(**{current_name: _q("-30"), prior_name: _q("-100")})

    assert result.value == Decimal("70.00")
    assert result.status == "ok"


@pytest.mark.parametrize(("formula", "current_name", "prior_name"), _GROWTH_CASES)
def test_rounding_to_two_decimal_places(formula, current_name, prior_name) -> None:
    """100/3 growth: 133.33% (ROUND_HALF_UP)."""
    result = formula(**{current_name: _q("233.33"), prior_name: _q("100")})

    assert result.value == Decimal("133.33")
    assert result.status == "ok"


@pytest.mark.parametrize(("formula", "current_name", "prior_name"), _GROWTH_CASES)
def test_type_error_on_non_quantity_input(formula, current_name, prior_name) -> None:
    with pytest.raises(TypeError):
        formula(**{current_name: Decimal("100"), prior_name: _q("100")})


@pytest.mark.parametrize(("formula", "current_name", "prior_name"), _GROWTH_CASES)
def test_unit_mismatch_returns_invalid_input(formula, current_name, prior_name) -> None:
    """KRW vs USD unit mismatch must return invalid_input, not a number."""
    result = formula(**{current_name: _q("110", "KRW"), prior_name: _q("100", "USD")})

    assert result.value is None
    assert result.status == "invalid_input"
    assert result.reason_code == "unit_mismatch"
