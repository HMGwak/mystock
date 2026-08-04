"""Authoritative JSON indicator-map validation and dispatch."""

from __future__ import annotations

import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from mystock.domain.amounts import Quantity
from mystock.l2a.registry import (
    IndicatorMapError,
    dispatch_formula,
    load_indicator_map,
    load_indicator_map_for_connection,
)
from mystock.manage.connection import open_layer1b

L1B_COLUMNS = {
    "fs_bs": {"corp_code", "period_end", "reprt_code", "total_liabilities", "total_equity"},
    "fs_is": {
        "corp_code",
        "period_end",
        "reprt_code",
        "operating_profit",
        "revenue",
        "net_income_parent",
    },
}


def _valid_payload() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "indicators": [
            {
                "code": "operating_profit_margin",
                "abbr": "OPM",
                "formula": "calculate_operating_profit_margin",
                "period_policy": "same_period",
                "inputs": {
                    "operating_profit": {
                        "table": "fs_is",
                        "column": "operating_profit",
                    },
                    "revenue": {"table": "fs_is", "column": "revenue"},
                },
            }
        ],
    }


def _write(tmp_path: Path, payload: object) -> Path:
    path = tmp_path / "indicator_map.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_shipped_map_is_the_exact_authoritative_scope(tmp_path: Path) -> None:
    conn = open_layer1b(tmp_path / "layer1b.db")
    definitions = load_indicator_map_for_connection(conn)
    conn.close()

    assert {definition.code for definition in definitions} == {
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
    assert all(
        {"code", "abbr", "formula", "period_policy", "inputs"}
        <= set(definition.raw_fields)
        <= {"code", "abbr", "formula", "period_policy", "inputs", "unit"}
        for definition in definitions
    )
    assert all(
        "selector" not in reference.raw_fields
        for item in definitions
        for reference in item.inputs.values()
    )


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda payload: payload.update(schema_version=2), "unsupported_schema_version"),
        (
            lambda payload: payload["indicators"][0].update(formula="unknown"),
            "unknown_formula",
        ),
        (
            lambda payload: payload["indicators"].append(payload["indicators"][0].copy()),
            "duplicate_indicator_code",
        ),
        (
            lambda payload: payload["indicators"][0]["inputs"].pop("revenue"),
            "formula_parameters_mismatch",
        ),
        (
            lambda payload: payload["indicators"][0]["inputs"].update(
                extra={"table": "fs_is", "column": "revenue"}
            ),
            "formula_parameters_mismatch",
        ),
        (
            lambda payload: payload["indicators"][0].update(period_policy="ttm"),
            "unsupported_period_policy",
        ),
        (
            lambda payload: payload["indicators"][0]["inputs"]["revenue"].update(
                table="future_table"
            ),
            "unknown_input_table",
        ),
        (
            lambda payload: payload["indicators"][0]["inputs"]["revenue"].update(
                column="future_column"
            ),
            "unknown_input_column",
        ),
        (
            lambda payload: payload["indicators"][0].update(selector="previous"),
            "unexpected_indicator_field",
        ),
    ],
)
def test_invalid_definitions_fail_before_dispatch(
    tmp_path: Path,
    mutate: Callable[[dict[str, Any]], None],
    code: str,
) -> None:
    payload = _valid_payload()
    mutate(payload)

    with pytest.raises(IndicatorMapError) as captured:
        load_indicator_map(_write(tmp_path, payload), l1b_columns=L1B_COLUMNS)

    assert captured.value.code == code


def test_malformed_json_fails_with_stable_code(tmp_path: Path) -> None:
    path = tmp_path / "indicator_map.json"
    path.write_text("{", encoding="utf-8")

    with pytest.raises(IndicatorMapError) as captured:
        load_indicator_map(path, l1b_columns=L1B_COLUMNS)

    assert captured.value.code == "malformed_indicator_map"


def test_valid_definition_dispatches_without_indicator_branching(tmp_path: Path) -> None:
    payload = _valid_payload()
    payload["indicators"][0]["code"] = "new_margin_definition"
    definition = load_indicator_map(
        _write(tmp_path, payload),
        l1b_columns=L1B_COLUMNS,
    )[0]

    result = dispatch_formula(
        definition,
        {
            "operating_profit": Quantity(Decimal("1"), "USD"),
            "revenue": Quantity(Decimal("4"), "USD"),
        },
    )

    assert (result.value_text, result.unit, result.status) == ("25", "%", "ok")
