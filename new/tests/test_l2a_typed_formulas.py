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
from mystock.l2a.formulas.profitability import (
    calculate_operating_profit_margin,
    calculate_return_on_ending_equity,
)
from mystock.l2a.formulas.solvency import calculate_debt_to_equity_ratio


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
