"""Typed quantity and pure formula contracts for Phase E."""

from __future__ import annotations

import ast
from collections.abc import Callable
from dataclasses import FrozenInstanceError
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest

from mystock.domain.amounts import Quantity
from mystock.l2a.formulas._core import FormulaResult
from mystock.l2a.formulas.activity import (
    calculate_inventory_turnover,
    calculate_receivables_turnover,
    calculate_total_asset_turnover,
)
from mystock.l2a.formulas.cashflow import (
    calculate_capex_ratio,
    calculate_cfo_margin,
    calculate_cfo_to_debt_ratio,
    calculate_fcf_margin,
    calculate_flow_cash_coverage,
    calculate_free_cash_flow,
    calculate_stock_cash_coverage,
)
from mystock.l2a.formulas.profitability import (
    calculate_cost_of_sales_ratio,
    calculate_gross_profit_margin,
    calculate_net_profit_margin,
    calculate_operating_profit_margin,
    calculate_return_on_average_assets,
    calculate_return_on_average_equity,
    calculate_return_on_ending_assets,
    calculate_return_on_ending_equity,
    calculate_return_on_invested_capital,
    calculate_sga_ratio,
    calculate_sga_to_gross_profit,
    calculate_total_cost_ratio,
)
from mystock.l2a.formulas.solvency import (
    calculate_borrowings_to_assets,
    calculate_cash_ratio,
    calculate_current_liabilities_ratio,
    calculate_current_ratio,
    calculate_debt_to_equity_ratio,
    calculate_equity_ratio,
    calculate_interest_coverage_ratio,
    calculate_quick_ratio,
)
from mystock.l2a.formulas.valuation import (
    calculate_price_earnings_ratio,
    calculate_price_to_book_ratio,
    calculate_price_to_cfo_ratio,
    calculate_price_to_sales_ratio,
    calculate_wacc,
)


def _q(value: str | None, unit: str = "KRW") -> Quantity:
    return Quantity(None if value is None else Decimal(value), unit)


def test_quantity_is_immutable_and_serializes_canonically() -> None:
    quantity = _q("1200.5000")

    assert quantity.value_text == "1200.5"
    assert quantity.to_json() == {"value": "1200.5", "unit": "KRW"}
    assert quantity.to_json_text() == '{"unit":"KRW","value":"1200.5"}'
    assert _q(None, "USD").to_json() == {"value": None, "unit": "USD"}
    field_name = "unit"
    with pytest.raises(FrozenInstanceError):
        setattr(quantity, field_name, "USD")


@pytest.mark.parametrize("unit", ["KRW", "USD"])
def test_operating_margin_accepts_matching_currencies(unit: str) -> None:
    result = calculate_operating_profit_margin(
        operating_profit=_q("1", unit),
        revenue=_q("5", unit),
    )

    assert result.value == Decimal("20.00")
    assert result.value_text == "20"
    assert result.unit == "%"
    assert result.status == "ok"
    assert result.reason_code is None


def test_formulas_reject_mixed_units_for_only_that_result() -> None:
    result = calculate_operating_profit_margin(
        operating_profit=_q("1", "KRW"),
        revenue=_q("5", "USD"),
    )

    assert result.value is None
    assert result.unit == "%"
    assert result.status == "invalid_input"
    assert result.reason_code == "unit_mismatch"


def test_missing_and_zero_denominator_have_distinct_contracts() -> None:
    missing = calculate_operating_profit_margin(
        operating_profit=_q(None),
        revenue=_q("5"),
    )
    zero = calculate_operating_profit_margin(
        operating_profit=_q("1"),
        revenue=_q("0"),
    )

    assert (missing.value, missing.unit, missing.status, missing.reason_code) == (
        None,
        "%",
        "missing",
        "missing_input",
    )
    assert (zero.value, zero.unit, zero.status, zero.reason_code) == (
        None,
        "%",
        "not_applicable",
        "zero_denominator",
    )


@pytest.mark.parametrize(
    ("formula", "numerator_name", "denominator_name"),
    [
        (calculate_operating_profit_margin, "operating_profit", "revenue"),
        (calculate_debt_to_equity_ratio, "total_liabilities", "total_equity"),
        (
            calculate_return_on_ending_equity,
            "net_income_parent",
            "total_equity",
        ),
        (calculate_current_ratio, "current_assets", "current_liabilities"),
        (calculate_equity_ratio, "total_equity", "total_assets"),
        (calculate_gross_profit_margin, "gross_profit", "revenue"),
        (calculate_net_profit_margin, "net_income_parent", "revenue"),
        (
            calculate_return_on_ending_assets,
            "net_income_parent",
            "total_assets",
        ),
        (calculate_cfo_margin, "cfo", "revenue"),
        (calculate_capex_ratio, "capex", "revenue"),
        (calculate_cash_ratio, "cash_end", "current_liabilities"),
        (
            calculate_current_liabilities_ratio,
            "current_liabilities",
            "total_liabilities",
        ),
        (calculate_cost_of_sales_ratio, "cost_of_sales", "revenue"),
        (calculate_sga_ratio, "sga", "revenue"),
        (calculate_sga_to_gross_profit, "sga", "gross_profit"),
        (calculate_cfo_to_debt_ratio, "cfo", "total_liabilities"),
    ],
)
def test_each_percentage_formula_owns_rounding_and_denominator_rules(
    formula: Callable[..., FormulaResult],
    numerator_name: str,
    denominator_name: str,
) -> None:
    rounded = formula(**{numerator_name: _q("1"), denominator_name: _q("6")})
    negative = formula(**{numerator_name: _q("1"), denominator_name: _q("-6")})

    assert (rounded.value_text, rounded.unit, rounded.status) == ("16.67", "%", "ok")
    assert (negative.value, negative.status, negative.reason_code) == (
        None,
        "invalid_input",
        "negative_denominator",
    )


def test_formulas_accept_typed_quantities_only() -> None:
    untyped_call = cast(Callable[..., FormulaResult], calculate_debt_to_equity_ratio)
    with pytest.raises(TypeError):
        untyped_call(
            total_liabilities=Decimal("1"),
            total_equity=_q("2"),
        )


def test_all_formula_descendants_are_io_free() -> None:
    root = Path(__file__).parents[1] / "mystock" / "l2a" / "formulas"
    forbidden_imports = {
        "http",
        "os",
        "pathlib",
        "requests",
        "socket",
        "sqlite3",
        "subprocess",
        "urllib",
    }
    forbidden_calls = {"connect", "open", "read_text", "read_bytes", "urlopen"}

    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text())
        imports = {
            alias.name.split(".", 1)[0]
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
            for alias in node.names
        }
        calls = {
            node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, (ast.Attribute, ast.Name))
        }
        assert not imports & forbidden_imports, path
        assert not calls & forbidden_calls, path

def test_quick_ratio_subtracts_inventories_before_dividing() -> None:
    result = calculate_quick_ratio(
        current_assets=_q("200"),
        inventories=_q("50"),
        current_liabilities=_q("100"),
    )
    missing = calculate_quick_ratio(
        current_assets=_q("200"),
        inventories=Quantity(value=None, unit="KRW"),
        current_liabilities=_q("100"),
    )

    assert (result.value_text, result.status) == ("150", "ok")
    assert (missing.value, missing.status, missing.reason_code) == (
        None,
        "missing",
        "missing_input",
    )


def test_total_cost_ratio_sums_inputs_before_dividing() -> None:
    result = calculate_total_cost_ratio(
        cost_of_sales=_q("200"),
        sga=_q("100"),
        revenue=_q("600"),
    )
    missing = calculate_total_cost_ratio(
        cost_of_sales=_q("200"),
        sga=Quantity(value=None, unit="KRW"),
        revenue=_q("600"),
    )

    assert (result.value_text, result.status) == ("50", "ok")
    assert (missing.value, missing.status, missing.reason_code) == (
        None,
        "missing",
        "missing_input",
    )


@pytest.mark.parametrize(
    ("formula", "numerator_name", "denominator_name"),
    [
        (
            calculate_interest_coverage_ratio,
            "operating_profit",
            "finance_costs",
        ),
        (calculate_total_asset_turnover, "revenue", "total_assets"),
        (calculate_inventory_turnover, "cost_of_sales", "inventories"),
        (calculate_receivables_turnover, "revenue", "trade_receivables"),
        (calculate_price_earnings_ratio, "market_cap", "net_income_parent"),
        (calculate_price_to_book_ratio, "market_cap", "total_equity"),
        (calculate_price_to_sales_ratio, "market_cap", "revenue"),
        (calculate_price_to_cfo_ratio, "market_cap", "cfo"),
    ],
)
def test_each_multiple_formula_uses_x_unit_and_rejects_non_positive_denominator(
    formula: Callable[..., FormulaResult],
    numerator_name: str,
    denominator_name: str,
) -> None:
    result = formula(**{numerator_name: _q("1"), denominator_name: _q("4")})
    negative = formula(**{numerator_name: _q("1"), denominator_name: _q("-4")})

    assert (result.value_text, result.unit, result.status) == ("0.25", "x", "ok")
    assert (negative.value, negative.status, negative.reason_code) == (
        None,
        "not_applicable",
        "non_positive_denominator",
    )


def test_fcf_margin_subtracts_capex_before_dividing() -> None:
    result = calculate_fcf_margin(
        cfo=_q("120"),
        capex=_q("20"),
        revenue=_q("200"),
    )
    missing = calculate_fcf_margin(
        cfo=_q("120"),
        capex=Quantity(value=None, unit="KRW"),
        revenue=_q("200"),
    )

    assert (result.value_text, result.status) == ("50", "ok")
    assert (missing.value, missing.status, missing.reason_code) == (
        None,
        "missing",
        "missing_input",
    )


def test_free_cash_flow_returns_currency_amount_and_allows_negative() -> None:
    result = calculate_free_cash_flow(cfo=_q("80"), capex=_q("100"))
    missing = calculate_free_cash_flow(
        cfo=_q("80"), capex=Quantity(value=None, unit="KRW")
    )

    assert (result.value_text, result.unit, result.status) == ("-20", "KRW", "ok")
    assert (missing.value, missing.status) == (None, "missing")


def test_average_return_formulas_average_ending_and_prior() -> None:
    roe = calculate_return_on_average_equity(
        net_income_parent=_q("10"),
        total_equity=_q("100"),
        prior_total_equity=_q("60"),
    )
    missing = calculate_return_on_average_equity(
        net_income_parent=_q("10"),
        total_equity=_q("100"),
        prior_total_equity=Quantity(value=None, unit="KRW"),
    )
    roa = calculate_return_on_average_assets(
        net_income_parent=_q("10"),
        total_assets=_q("300"),
        prior_total_assets=_q("100"),
    )

    assert (roe.value_text, roe.status) == ("12.5", "ok")
    assert (missing.value, missing.status) == (None, "missing")
    assert (roa.value_text, roa.status) == ("5", "ok")


def test_return_on_invested_capital_computes_nopat_and_average_invested_capital() -> None:
    result = calculate_return_on_invested_capital(
        operating_profit=_q("100"),
        income_tax_expense=_q("25"),
        profit_before_tax=_q("125"),
        short_term_borrowings=_q("50"),
        current_long_term_borrowings=Quantity(value=None, unit="KRW"),
        current_bonds=Quantity(value=None, unit="KRW"),
        long_term_borrowings=Quantity(value=None, unit="KRW"),
        bonds_payable=Quantity(value=None, unit="KRW"),
        total_equity=_q("150"),
        prior_short_term_borrowings=Quantity(value=None, unit="KRW"),
        prior_current_long_term_borrowings=Quantity(value=None, unit="KRW"),
        prior_current_bonds=Quantity(value=None, unit="KRW"),
        prior_long_term_borrowings=Quantity(value=None, unit="KRW"),
        prior_bonds_payable=Quantity(value=None, unit="KRW"),
        prior_total_equity=_q("100"),
    )
    missing = calculate_return_on_invested_capital(
        operating_profit=_q("100"),
        income_tax_expense=_q("25"),
        profit_before_tax=_q("125"),
        short_term_borrowings=_q("50"),
        current_long_term_borrowings=Quantity(value=None, unit="KRW"),
        current_bonds=Quantity(value=None, unit="KRW"),
        long_term_borrowings=Quantity(value=None, unit="KRW"),
        bonds_payable=Quantity(value=None, unit="KRW"),
        total_equity=_q("150"),
        prior_short_term_borrowings=Quantity(value=None, unit="KRW"),
        prior_current_long_term_borrowings=Quantity(value=None, unit="KRW"),
        prior_current_bonds=Quantity(value=None, unit="KRW"),
        prior_long_term_borrowings=Quantity(value=None, unit="KRW"),
        prior_bonds_payable=Quantity(value=None, unit="KRW"),
        prior_total_equity=Quantity(value=None, unit="KRW"),
    )
    loss_before_tax = calculate_return_on_invested_capital(
        operating_profit=_q("100"),
        income_tax_expense=_q("25"),
        profit_before_tax=_q("-50"),
        short_term_borrowings=_q("50"),
        current_long_term_borrowings=Quantity(value=None, unit="KRW"),
        current_bonds=Quantity(value=None, unit="KRW"),
        long_term_borrowings=Quantity(value=None, unit="KRW"),
        bonds_payable=Quantity(value=None, unit="KRW"),
        total_equity=_q("150"),
        prior_short_term_borrowings=Quantity(value=None, unit="KRW"),
        prior_current_long_term_borrowings=Quantity(value=None, unit="KRW"),
        prior_current_bonds=Quantity(value=None, unit="KRW"),
        prior_long_term_borrowings=Quantity(value=None, unit="KRW"),
        prior_bonds_payable=Quantity(value=None, unit="KRW"),
        prior_total_equity=_q("100"),
    )

    assert (result.value_text, result.unit, result.status) == ("53.33", "%", "ok")
    assert (missing.value, missing.status) == (None, "missing")
    assert (loss_before_tax.value_text, loss_before_tax.status) == ("66.67", "ok")


def test_borrowings_to_assets_sums_present_lines_and_needs_at_least_one() -> None:
    result = calculate_borrowings_to_assets(
        short_term_borrowings=_q("30"),
        current_long_term_borrowings=Quantity(value=None, unit="KRW"),
        current_bonds=Quantity(value=None, unit="KRW"),
        long_term_borrowings=_q("50"),
        bonds_payable=Quantity(value=None, unit="KRW"),
        total_assets=_q("200"),
    )
    missing = calculate_borrowings_to_assets(
        short_term_borrowings=Quantity(value=None, unit="KRW"),
        current_long_term_borrowings=Quantity(value=None, unit="KRW"),
        current_bonds=Quantity(value=None, unit="KRW"),
        long_term_borrowings=Quantity(value=None, unit="KRW"),
        bonds_payable=Quantity(value=None, unit="KRW"),
        total_assets=_q("200"),
    )

    assert (result.value_text, result.status) == ("40", "ok")
    assert (missing.value, missing.status) == (None, "missing")


def test_coverage_formulas_use_x_unit_and_missing_when_no_short_term_debt() -> None:
    flow = calculate_flow_cash_coverage(
        cfo=_q("50"),
        short_term_borrowings=_q("100"),
        current_long_term_borrowings=Quantity(value=None, unit="KRW"),
        current_bonds=Quantity(value=None, unit="KRW"),
    )
    no_debt = calculate_stock_cash_coverage(
        cash_and_equivalents=_q("80"),
        short_term_financial_assets=Quantity(value=None, unit="KRW"),
        short_term_borrowings=Quantity(value=None, unit="KRW"),
        current_long_term_borrowings=Quantity(value=None, unit="KRW"),
        current_bonds=Quantity(value=None, unit="KRW"),
    )

    assert (flow.value_text, flow.unit, flow.status) == ("0.5", "x", "ok")
    assert (no_debt.value, no_debt.status) == (None, "missing")


def _wacc_kwargs(**overrides: object) -> dict[str, Quantity]:
    base: dict[str, Quantity] = {
        "market_cap_common": Quantity(Decimal("800"), "KRW"),
        "market_cap_preferred": Quantity(Decimal("200"), "KRW"),
        "preferred_dividend_yield": Quantity(Decimal("4.0"), "%"),
        "beta": Quantity(Decimal("1.0"), "1"),
        "risk_free": Quantity(Decimal("0.03"), "1"),
        "erp": Quantity(Decimal("0.05"), "1"),
        "interest_expense": Quantity(Decimal("10"), "KRW"),
        "finance_costs": Quantity(Decimal("12"), "KRW"),
        "profit_before_tax": Quantity(Decimal("100"), "KRW"),
        "marginal_tax_rate": Quantity(Decimal("0.25"), "1"),
        "short_term_borrowings": Quantity(Decimal("100"), "KRW"),
        "current_long_term_borrowings": Quantity(None, "KRW"),
        "current_bonds": Quantity(None, "KRW"),
        "long_term_borrowings": Quantity(Decimal("100"), "KRW"),
        "bonds_payable": Quantity(None, "KRW"),
        "prior_short_term_borrowings": Quantity(Decimal("100"), "KRW"),
        "prior_current_long_term_borrowings": Quantity(None, "KRW"),
        "prior_current_bonds": Quantity(None, "KRW"),
        "prior_long_term_borrowings": Quantity(Decimal("100"), "KRW"),
        "prior_bonds_payable": Quantity(None, "KRW"),
    }
    base.update(overrides)
    return base


def test_wacc_blends_equity_preferred_and_debt_costs() -> None:
    # Re = 3% + 1.0*5% = 8%; Rp = 4%; Rd = 10/200 = 5%; after tax 3.75%
    # weights E_c 800, E_p 200, D 200 (total 1200)
    # WACC = (800*8 + 200*4 + 200*3.75)/1200 = (6400+800+750)/1200 = 6.625%
    result = calculate_wacc(**_wacc_kwargs())
    assert (result.value_text, result.unit, result.status) == ("6.63", "%", "ok")


def test_wacc_unlevered_equals_cost_of_equity() -> None:
    none_q = Quantity(None, "KRW")
    result = calculate_wacc(
        **_wacc_kwargs(
            market_cap_preferred=none_q,
            short_term_borrowings=none_q,
            long_term_borrowings=none_q,
            prior_short_term_borrowings=none_q,
            prior_long_term_borrowings=none_q,
        )
    )
    assert (result.value_text, result.status) == ("8", "ok")


def test_wacc_missing_when_beta_or_market_cap_absent() -> None:
    missing_beta = calculate_wacc(**_wacc_kwargs(beta=Quantity(None, "1")))
    missing_cap = calculate_wacc(
        **_wacc_kwargs(market_cap_common=Quantity(None, "KRW"))
    )
    assert missing_beta.status == "missing"
    assert missing_cap.status == "missing"


def test_wacc_flags_rd_outlier_but_keeps_value() -> None:
    result = calculate_wacc(**_wacc_kwargs(interest_expense=Quantity(Decimal("80"), "KRW")))
    assert result.status == "ok"
    assert result.reason_code == "rd_outlier"


def test_wacc_ignores_tax_shield_when_pretax_income_nonpositive() -> None:
    loss = calculate_wacc(**_wacc_kwargs(profit_before_tax=Quantity(Decimal("-5"), "KRW")))
    # t=0 -> debt term = 200*5/1200 = 0.8333; total = (6400+800+1000)/1200 = 6.833
    assert (loss.value_text, loss.status) == ("6.83", "ok")
