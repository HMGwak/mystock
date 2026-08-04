"""Unit tests for ROIC-WACC spread formula (spread.py)."""

from __future__ import annotations

from decimal import Decimal

from mystock.domain.amounts import Quantity
from mystock.l2a.formulas.profitability import calculate_return_on_invested_capital
from mystock.l2a.formulas.spread import calculate_roic_wacc_spread
from mystock.l2a.formulas.valuation import calculate_wacc


def _q(value: str | None, unit: str = "KRW") -> Quantity:
    return Quantity(None if value is None else Decimal(value), unit)


# ---------------------------------------------------------------------------
# Shared baseline kwargs builder
# ---------------------------------------------------------------------------

def _spread_kwargs(**overrides: object) -> dict[str, Quantity]:
    """Return a fully specified, valid set of inputs for calculate_roic_wacc_spread."""
    base: dict[str, Quantity] = {
        # ROIC inputs
        "operating_profit": _q("100"),
        "income_tax_expense": _q("25"),
        "profit_before_tax": _q("125"),
        "total_equity": _q("150"),
        "prior_total_equity": _q("100"),
        # Shared borrowing inputs
        "short_term_borrowings": _q("50"),
        "current_long_term_borrowings": Quantity(None, "KRW"),
        "current_bonds": Quantity(None, "KRW"),
        "long_term_borrowings": Quantity(None, "KRW"),
        "bonds_payable": Quantity(None, "KRW"),
        "prior_short_term_borrowings": Quantity(None, "KRW"),
        "prior_current_long_term_borrowings": Quantity(None, "KRW"),
        "prior_current_bonds": Quantity(None, "KRW"),
        "prior_long_term_borrowings": Quantity(None, "KRW"),
        "prior_bonds_payable": Quantity(None, "KRW"),
        # WACC-only inputs
        "market_cap_common": Quantity(Decimal("800"), "KRW"),
        "market_cap_preferred": Quantity(Decimal("200"), "KRW"),
        "preferred_dividend_yield": Quantity(Decimal("4.0"), "%"),
        "beta": Quantity(Decimal("1.0"), "1"),
        "interest_expense": Quantity(Decimal("10"), "KRW"),
        "finance_costs": Quantity(Decimal("12"), "KRW"),
        "marginal_tax_rate": Quantity(Decimal("0.25"), "1"),
        "risk_free": Quantity(Decimal("0.03"), "1"),
        "erp": Quantity(Decimal("0.05"), "1"),
    }
    base.update(overrides)
    return base  # type: ignore[return-value]


def _roic_kwargs_from_spread(kwargs: dict) -> dict:
    return {
        "operating_profit": kwargs["operating_profit"],
        "income_tax_expense": kwargs["income_tax_expense"],
        "profit_before_tax": kwargs["profit_before_tax"],
        "short_term_borrowings": kwargs["short_term_borrowings"],
        "current_long_term_borrowings": kwargs["current_long_term_borrowings"],
        "current_bonds": kwargs["current_bonds"],
        "long_term_borrowings": kwargs["long_term_borrowings"],
        "bonds_payable": kwargs["bonds_payable"],
        "total_equity": kwargs["total_equity"],
        "prior_short_term_borrowings": kwargs["prior_short_term_borrowings"],
        "prior_current_long_term_borrowings": kwargs["prior_current_long_term_borrowings"],
        "prior_current_bonds": kwargs["prior_current_bonds"],
        "prior_long_term_borrowings": kwargs["prior_long_term_borrowings"],
        "prior_bonds_payable": kwargs["prior_bonds_payable"],
        "prior_total_equity": kwargs["prior_total_equity"],
    }


def _wacc_kwargs_from_spread(kwargs: dict) -> dict:
    return {
        "market_cap_common": kwargs["market_cap_common"],
        "market_cap_preferred": kwargs["market_cap_preferred"],
        "preferred_dividend_yield": kwargs["preferred_dividend_yield"],
        "beta": kwargs["beta"],
        "risk_free": kwargs["risk_free"],
        "erp": kwargs["erp"],
        "interest_expense": kwargs["interest_expense"],
        "finance_costs": kwargs["finance_costs"],
        "profit_before_tax": kwargs["profit_before_tax"],
        "marginal_tax_rate": kwargs["marginal_tax_rate"],
        "short_term_borrowings": kwargs["short_term_borrowings"],
        "current_long_term_borrowings": kwargs["current_long_term_borrowings"],
        "current_bonds": kwargs["current_bonds"],
        "long_term_borrowings": kwargs["long_term_borrowings"],
        "bonds_payable": kwargs["bonds_payable"],
        "prior_short_term_borrowings": kwargs["prior_short_term_borrowings"],
        "prior_current_long_term_borrowings": kwargs["prior_current_long_term_borrowings"],
        "prior_current_bonds": kwargs["prior_current_bonds"],
        "prior_long_term_borrowings": kwargs["prior_long_term_borrowings"],
        "prior_bonds_payable": kwargs["prior_bonds_payable"],
    }


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_spread_ok_status_with_valid_inputs() -> None:
    """Valid inputs should produce ok status and a numeric spread."""
    result = calculate_roic_wacc_spread(**_spread_kwargs())

    assert result.status == "ok"
    assert result.value is not None
    assert result.unit == "%"
    assert result.reason_code is None


def test_spread_equals_roic_minus_wacc() -> None:
    """Spread value must exactly equal individually computed ROIC − WACC."""
    kwargs = _spread_kwargs()
    spread_result = calculate_roic_wacc_spread(**kwargs)

    roic_result = calculate_return_on_invested_capital(**_roic_kwargs_from_spread(kwargs))
    wacc_result = calculate_wacc(**_wacc_kwargs_from_spread(kwargs))

    assert roic_result.status == "ok"
    assert wacc_result.status == "ok"
    assert spread_result.status == "ok"

    expected = (roic_result.value - wacc_result.value).quantize(Decimal("0.01"))
    assert spread_result.value == expected


def test_spread_missing_propagates_from_roic_when_operating_profit_none() -> None:
    """If operating_profit is None, ROIC fails → spread returns missing."""
    result = calculate_roic_wacc_spread(
        **_spread_kwargs(operating_profit=Quantity(None, "KRW"))
    )

    assert result.value is None
    assert result.status == "missing"


def test_spread_missing_propagates_from_wacc_when_market_cap_none() -> None:
    """If market_cap_common is None, WACC fails → spread returns missing."""
    result = calculate_roic_wacc_spread(
        **_spread_kwargs(market_cap_common=Quantity(None, "KRW"))
    )

    assert result.value is None
    assert result.status == "missing"


def test_spread_negative_value_is_still_ok_status() -> None:
    """A negative spread (value destruction) is a valid numeric result, not an error."""
    # Force ROIC to be very low: tiny operating profit vs large equity
    kwargs = _spread_kwargs(
        operating_profit=_q("1"),
        income_tax_expense=_q("0"),
        profit_before_tax=_q("1"),
        total_equity=_q("10000"),
        prior_total_equity=_q("10000"),
    )
    result = calculate_roic_wacc_spread(**kwargs)

    assert result.status == "ok"
    assert result.value is not None
    assert result.value < Decimal("0"), "Expected a negative spread (value destruction)"
    assert result.unit == "%"


def test_spread_missing_propagates_from_roic_when_prior_equity_none() -> None:
    """If prior_total_equity is None, ROIC average invested capital fails → missing."""
    result = calculate_roic_wacc_spread(
        **_spread_kwargs(prior_total_equity=Quantity(None, "KRW"))
    )

    assert result.value is None
    assert result.status == "missing"
