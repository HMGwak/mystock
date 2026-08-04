"""Pure ROIC-WACC spread formula over explicit typed quantities."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from mystock.domain.amounts import Quantity
from mystock.l2a.formulas._core import FormulaResult


def calculate_roic_wacc_spread(
    *,
    # --- ROIC inputs ---
    operating_profit: Quantity,
    income_tax_expense: Quantity,
    profit_before_tax: Quantity,
    total_equity: Quantity,
    prior_total_equity: Quantity,
    # --- Shared borrowing inputs (used by both ROIC and WACC) ---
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
    # --- WACC-only inputs ---
    market_cap_common: Quantity,
    market_cap_preferred: Quantity,
    preferred_dividend_yield: Quantity,
    beta: Quantity,
    interest_expense: Quantity,
    finance_costs: Quantity,
    marginal_tax_rate: Quantity,
    risk_free: Quantity,
    erp: Quantity,
) -> FormulaResult:
    """Return ROIC minus WACC (%) as an EVA economic spread indicator.

    Computes both ROIC and WACC independently from the same L1b inputs,
    without reading from layer2a.db. A positive spread indicates value creation
    above the cost of capital.
    """
    from mystock.l2a.formulas.profitability import calculate_return_on_invested_capital
    from mystock.l2a.formulas.valuation import calculate_wacc

    roic_result = calculate_return_on_invested_capital(
        operating_profit=operating_profit,
        income_tax_expense=income_tax_expense,
        profit_before_tax=profit_before_tax,
        short_term_borrowings=short_term_borrowings,
        current_long_term_borrowings=current_long_term_borrowings,
        current_bonds=current_bonds,
        long_term_borrowings=long_term_borrowings,
        bonds_payable=bonds_payable,
        total_equity=total_equity,
        prior_short_term_borrowings=prior_short_term_borrowings,
        prior_current_long_term_borrowings=prior_current_long_term_borrowings,
        prior_current_bonds=prior_current_bonds,
        prior_long_term_borrowings=prior_long_term_borrowings,
        prior_bonds_payable=prior_bonds_payable,
        prior_total_equity=prior_total_equity,
    )
    wacc_result = calculate_wacc(
        market_cap_common=market_cap_common,
        market_cap_preferred=market_cap_preferred,
        preferred_dividend_yield=preferred_dividend_yield,
        beta=beta,
        risk_free=risk_free,
        erp=erp,
        interest_expense=interest_expense,
        finance_costs=finance_costs,
        profit_before_tax=profit_before_tax,
        marginal_tax_rate=marginal_tax_rate,
        short_term_borrowings=short_term_borrowings,
        current_long_term_borrowings=current_long_term_borrowings,
        current_bonds=current_bonds,
        long_term_borrowings=long_term_borrowings,
        bonds_payable=bonds_payable,
        prior_short_term_borrowings=prior_short_term_borrowings,
        prior_current_long_term_borrowings=prior_current_long_term_borrowings,
        prior_current_bonds=prior_current_bonds,
        prior_long_term_borrowings=prior_long_term_borrowings,
        prior_bonds_payable=prior_bonds_payable,
    )
    if roic_result.status != "ok":
        return FormulaResult(None, "%", roic_result.status, roic_result.reason_code)
    if wacc_result.status != "ok":
        return FormulaResult(None, "%", wacc_result.status, wacc_result.reason_code)
    spread = (roic_result.value - wacc_result.value).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return FormulaResult(spread, "%", "ok")
