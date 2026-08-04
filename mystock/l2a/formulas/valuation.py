"""Pure valuation formulas over explicit typed quantities."""

from __future__ import annotations

from mystock.domain.amounts import Quantity
from mystock.l2a.formulas._core import FormulaResult, multiple_ratio


def calculate_price_earnings_ratio(
    *, market_cap: Quantity, net_income_parent: Quantity
) -> FormulaResult:
    """Return market cap divided by parent net income as a multiple."""
    return multiple_ratio(numerator=market_cap, denominator=net_income_parent)


def calculate_price_to_book_ratio(
    *, market_cap: Quantity, total_equity: Quantity
) -> FormulaResult:
    """Return market cap divided by total equity as a multiple."""
    return multiple_ratio(numerator=market_cap, denominator=total_equity)


def calculate_price_to_sales_ratio(
    *, market_cap: Quantity, revenue: Quantity
) -> FormulaResult:
    """Return market cap divided by revenue as a multiple."""
    return multiple_ratio(numerator=market_cap, denominator=revenue)


def calculate_price_to_cfo_ratio(
    *, market_cap: Quantity, cfo: Quantity
) -> FormulaResult:
    """Return market cap divided by operating cash flow as a multiple."""
    return multiple_ratio(numerator=market_cap, denominator=cfo)


def calculate_wacc(
    *,
    market_cap_common: Quantity,
    market_cap_preferred: Quantity,
    preferred_dividend_yield: Quantity,
    beta: Quantity,
    risk_free: Quantity,
    erp: Quantity,
    interest_expense: Quantity,
    finance_costs: Quantity,
    profit_before_tax: Quantity,
    marginal_tax_rate: Quantity,
    short_term_borrowings: Quantity,
    current_long_term_borrowings: Quantity,
    current_bonds: Quantity,
    long_term_borrowings: Quantity,
    bonds_payable: Quantity,
    prior_short_term_borrowings: Quantity,
    prior_current_long_term_borrowings: Quantity,
    prior_current_bonds: Quantity,
    prior_long_term_borrowings: Quantity,
    prior_bonds_payable: Quantity,
) -> FormulaResult:
    """Return display-scale WACC blending CAPM equity, preferred, and debt."""
    from decimal import ROUND_HALF_UP, Decimal

    from mystock.l2a.formulas._core import sum_quantities

    for quantity in (beta, risk_free, erp, market_cap_common):
        if quantity.value is None:
            return FormulaResult(None, "%", "missing", "missing_input")
    e_common = market_cap_common.value
    e_preferred = (
        market_cap_preferred.value
        if market_cap_preferred.value is not None
        else Decimal("0")
    )
    if e_common <= 0:
        return FormulaResult(None, "%", "missing", "missing_input")

    re_ = risk_free.value + beta.value * erp.value

    current_debt = sum_quantities(
        short_term_borrowings,
        current_long_term_borrowings,
        current_bonds,
        long_term_borrowings,
        bonds_payable,
    )
    prior_debt = sum_quantities(
        prior_short_term_borrowings,
        prior_current_long_term_borrowings,
        prior_current_bonds,
        prior_long_term_borrowings,
        prior_bonds_payable,
    )
    debt_now = current_debt.value if current_debt.value is not None else Decimal("0")
    debt_before = prior_debt.value if prior_debt.value is not None else debt_now
    if debt_now < 0 or debt_before < 0:
        return FormulaResult(None, "%", "invalid_input", "negative_debt")

    total = e_common + e_preferred + debt_now
    wacc = re_ * e_common

    if e_preferred > 0:
        if preferred_dividend_yield.value is None:
            rp = re_
        else:
            rp = preferred_dividend_yield.value / 100
        wacc += rp * e_preferred

    reason: str | None = None
    if debt_now > 0:
        average_debt = (debt_now + debt_before) / 2
        if average_debt <= 0:
            return FormulaResult(None, "%", "missing", "missing_input")
        cost_source = (
            interest_expense.value
            if interest_expense.value is not None
            else finance_costs.value
        )
        if cost_source is None:
            return FormulaResult(None, "%", "missing", "missing_input")
        rd = cost_source / average_debt
        rf = risk_free.value
        if rd < rf or rd > rf + Decimal("0.15"):
            reason = "rd_outlier"
        tax = marginal_tax_rate.value if marginal_tax_rate.value is not None else Decimal("0")
        if profit_before_tax.value is not None and profit_before_tax.value <= 0:
            tax = Decimal("0")
        wacc += rd * (1 - tax) * debt_now

    value = (wacc / total * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return FormulaResult(value, "%", "ok", reason)
