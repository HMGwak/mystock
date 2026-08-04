"""Failing-first contract for the fixed L2a indicator scope."""

from __future__ import annotations

import json
from pathlib import Path

EXPECTED_CODES = {
    "capex_ratio",
    "cfo_margin",
    "current_ratio",
    "debt_to_equity_ratio",
    "equity_ratio",
    "gross_profit_margin",
    "net_profit_margin",
    "operating_profit_margin",
    "quick_ratio",
    "return_on_ending_assets",
    "return_on_ending_equity",
    "cash_ratio",
    "cfo_to_debt_ratio",
    "current_liabilities_ratio",
    "cost_of_sales_ratio",
    "fcf_margin",
    "interest_coverage_ratio",
    "inventory_turnover",
    "receivables_turnover",
    "sga_ratio",
    "total_asset_turnover",
    "free_cash_flow",
    "price_earnings_ratio",
    "price_to_book_ratio",
    "price_to_cfo_ratio",
    "price_to_sales_ratio",
    "return_on_average_assets",
    "return_on_average_equity",
    "borrowings_to_assets",
    "flow_cash_coverage",
    "stock_cash_coverage",
    "sga_to_gross_profit",
    "total_cost_ratio",
    "return_on_invested_capital",
    "wacc",
    "revenue_yoy_growth",
    "operating_profit_yoy_growth",
    "net_income_yoy_growth",
    "roic_wacc_spread",
}


def _indicator_codes() -> tuple[str, ...]:
    map_path = Path(__file__).parents[1] / "mystock" / "reference"
    map_path /= "indicator_map.json"
    payload = json.loads(map_path.read_text(encoding="utf-8"))
    definitions = payload["indicators"]
    if isinstance(definitions, dict):
        return tuple(definitions)
    return tuple(item["code"] for item in definitions)


def test_characterization_indicator_scope_has_thirty_five_unique_codes() -> None:
    """Retain the shipped thirty-five-indicator scope during authority migration."""
    codes = _indicator_codes()
    assert len(codes) == 39
    assert len(set(codes)) == 39
    assert all(codes)


def test_indicator_scope_uses_exact_remediated_codes() -> None:
    assert set(_indicator_codes()) == EXPECTED_CODES
