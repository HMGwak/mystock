"""Strict loading, validation, and dispatch for the authoritative indicator map."""

from __future__ import annotations

import inspect
import json
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Literal, cast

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
from mystock.l2a.formulas.growth import (
    calculate_net_income_yoy_growth,
    calculate_operating_profit_yoy_growth,
    calculate_revenue_yoy_growth,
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
from mystock.l2a.formulas.spread import calculate_roic_wacc_spread
from mystock.l2a.formulas.valuation import (
    calculate_price_earnings_ratio,
    calculate_price_to_book_ratio,
    calculate_price_to_cfo_ratio,
    calculate_price_to_sales_ratio,
    calculate_wacc,
)

type Formula = Callable[..., FormulaResult]
type PeriodPolicy = Literal["same_period", "annual_only"]

MAP_PATH = Path(__file__).parents[1] / "reference" / "indicator_map.json"
FORMULA_WHITELIST: Mapping[str, Formula] = MappingProxyType(
    {
        "calculate_operating_profit_margin": calculate_operating_profit_margin,
        "calculate_debt_to_equity_ratio": calculate_debt_to_equity_ratio,
        "calculate_return_on_ending_equity": calculate_return_on_ending_equity,
        "calculate_current_ratio": calculate_current_ratio,
        "calculate_quick_ratio": calculate_quick_ratio,
        "calculate_equity_ratio": calculate_equity_ratio,
        "calculate_gross_profit_margin": calculate_gross_profit_margin,
        "calculate_net_profit_margin": calculate_net_profit_margin,
        "calculate_return_on_ending_assets": calculate_return_on_ending_assets,
        "calculate_cfo_margin": calculate_cfo_margin,
        "calculate_capex_ratio": calculate_capex_ratio,
        "calculate_cash_ratio": calculate_cash_ratio,
        "calculate_current_liabilities_ratio": calculate_current_liabilities_ratio,
        "calculate_interest_coverage_ratio": calculate_interest_coverage_ratio,
        "calculate_cost_of_sales_ratio": calculate_cost_of_sales_ratio,
        "calculate_sga_ratio": calculate_sga_ratio,
        "calculate_fcf_margin": calculate_fcf_margin,
        "calculate_cfo_to_debt_ratio": calculate_cfo_to_debt_ratio,
        "calculate_total_asset_turnover": calculate_total_asset_turnover,
        "calculate_inventory_turnover": calculate_inventory_turnover,
        "calculate_receivables_turnover": calculate_receivables_turnover,
        "calculate_free_cash_flow": calculate_free_cash_flow,
        "calculate_price_earnings_ratio": calculate_price_earnings_ratio,
        "calculate_price_to_book_ratio": calculate_price_to_book_ratio,
        "calculate_price_to_sales_ratio": calculate_price_to_sales_ratio,
        "calculate_price_to_cfo_ratio": calculate_price_to_cfo_ratio,
        "calculate_return_on_average_equity": calculate_return_on_average_equity,
        "calculate_return_on_average_assets": calculate_return_on_average_assets,
        "calculate_return_on_invested_capital": calculate_return_on_invested_capital,
        "calculate_total_cost_ratio": calculate_total_cost_ratio,
        "calculate_sga_to_gross_profit": calculate_sga_to_gross_profit,
        "calculate_borrowings_to_assets": calculate_borrowings_to_assets,
        "calculate_flow_cash_coverage": calculate_flow_cash_coverage,
        "calculate_stock_cash_coverage": calculate_stock_cash_coverage,
        "calculate_wacc": calculate_wacc,
        "calculate_revenue_yoy_growth": calculate_revenue_yoy_growth,
        "calculate_operating_profit_yoy_growth": calculate_operating_profit_yoy_growth,
        "calculate_net_income_yoy_growth": calculate_net_income_yoy_growth,
        "calculate_roic_wacc_spread": calculate_roic_wacc_spread,
    }
)
_MAP_FIELDS = {"schema_version", "indicators"}
_REQUIRED_INDICATOR_FIELDS = {"code", "abbr", "formula", "period_policy", "inputs"}
_OPTIONAL_INDICATOR_FIELDS = {"unit"}
_INPUT_FIELDS = {"table", "column"}
_PERIOD_POLICIES = {"same_period", "annual_only"}


class IndicatorMapError(ValueError):
    """A stable pre-calculation indicator-map validation failure."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class InputReference:
    table: str
    column: str
    period: str | None = None
    stock_kind: str | None = None
    raw_fields: tuple[str, ...] = ("table", "column")


@dataclass(frozen=True, slots=True)
class IndicatorDefinition:
    code: str
    abbr: str
    formula: str
    period_policy: PeriodPolicy
    inputs: Mapping[str, InputReference]
    unit: str = "%"
    raw_fields: tuple[str, ...] = ("code", "abbr", "formula", "period_policy", "inputs")

    @property
    def table_name(self) -> str:
        return f"{self.abbr}_{self.code}"


def _fail(code: str, message: str) -> IndicatorMapError:
    return IndicatorMapError(code, message)


def _object(value: object, *, code: str, label: str) -> dict[str, object]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise _fail(code, f"{label} must be a JSON object")
    return value


def _text(value: object, *, code: str, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise _fail(code, f"{label} must be non-empty text")
    return value


def _parse_definition(
    value: object,
    *,
    l1b_columns: Mapping[str, set[str]] | None,
) -> IndicatorDefinition:
    raw = _object(value, code="invalid_indicator", label="indicator")
    fields = set(raw)
    if not _REQUIRED_INDICATOR_FIELDS <= fields:
        raise _fail("missing_indicator_field", "indicator fields are incomplete")
    allowed = _REQUIRED_INDICATOR_FIELDS | _OPTIONAL_INDICATOR_FIELDS
    if not fields <= allowed:
        raise _fail(
            "unexpected_indicator_field",
            f"unexpected indicator fields: {sorted(fields - allowed)}",
        )

    code = _text(raw["code"], code="invalid_indicator_code", label="code")
    abbr = _text(raw["abbr"], code="invalid_indicator_abbr", label="abbr")
    if not abbr.isascii() or not abbr.isupper() or not abbr.isalnum():
        raise _fail(
            "invalid_indicator_abbr",
            "abbr must be uppercase ASCII alphanumeric",
        )
    formula_name = _text(raw["formula"], code="unknown_formula", label="formula")
    formula = FORMULA_WHITELIST.get(formula_name)
    if formula is None:
        raise _fail("unknown_formula", f"formula is not whitelisted: {formula_name}")

    policy = _text(
        raw["period_policy"],
        code="unsupported_period_policy",
        label="period_policy",
    )
    if policy not in _PERIOD_POLICIES:
        raise _fail("unsupported_period_policy", f"unsupported period policy: {policy}")
    period_policy = cast(PeriodPolicy, policy)

    raw_inputs = _object(raw["inputs"], code="invalid_inputs", label="inputs")
    parameters = set(inspect.signature(formula).parameters)
    if set(raw_inputs) != parameters:
        raise _fail(
            "formula_parameters_mismatch",
            f"{code} inputs must be {sorted(parameters)}",
        )

    inputs: dict[str, InputReference] = {}
    for variable, raw_reference in raw_inputs.items():
        reference = _object(
            raw_reference,
            code="invalid_input_reference",
            label=f"input {variable}",
        )
        if not _INPUT_FIELDS <= set(reference) <= (
            _INPUT_FIELDS | {"period", "stock_kind"}
        ):
            raise _fail(
                "unexpected_input_field",
                f"{variable} must define only table, column, period, stock_kind",
            )
        period = None
        if "period" in reference:
            period = _text(
                reference["period"], code="unsupported_input_period", label="period"
            )
            if period != "prior_year":
                raise _fail(
                    "unsupported_input_period",
                    f"unsupported input period: {period}",
                )
        table = _text(reference["table"], code="unknown_input_table", label="table")
        column = _text(reference["column"], code="unknown_input_column", label="column")
        if l1b_columns is not None and table != "_reference":
            if table not in l1b_columns:
                raise _fail("unknown_input_table", f"unknown L1b table: {table}")
            if column not in l1b_columns[table]:
                raise _fail(
                    "unknown_input_column",
                    f"unknown L1b column: {table}.{column}",
                )
        stock_kind = None
        if "stock_kind" in reference:
            stock_kind = _text(
                reference["stock_kind"],
                code="invalid_stock_kind",
                label="stock_kind",
            )
        inputs[variable] = InputReference(
            table,
            column,
            period=period,
            stock_kind=stock_kind,
            raw_fields=tuple(sorted(reference)),
        )

    unit = "%"
    if "unit" in raw:
        unit = _text(raw["unit"], code="invalid_indicator_unit", label="unit")
        if not unit.isascii():
            raise _fail("invalid_indicator_unit", "unit must be ASCII text")
    return IndicatorDefinition(
        code=code,
        abbr=abbr,
        formula=formula_name,
        period_policy=period_policy,
        inputs=MappingProxyType(inputs),
        unit=unit,
        raw_fields=tuple(sorted(fields)),
    )


def load_indicator_map(
    path: Path | str = MAP_PATH,
    *,
    l1b_columns: Mapping[str, set[str]] | None = None,
) -> tuple[IndicatorDefinition, ...]:
    """Load and validate all definitions before calculation starts."""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise _fail("malformed_indicator_map", str(error)) from error
    root = _object(payload, code="malformed_indicator_map", label="indicator map")
    if set(root) != _MAP_FIELDS:
        raise _fail("unexpected_map_field", "map must define schema_version and indicators")
    if root["schema_version"] != 1:
        raise _fail(
            "unsupported_schema_version",
            f"unsupported schema version: {root['schema_version']!r}",
        )
    raw_definitions = root["indicators"]
    if not isinstance(raw_definitions, list):
        raise _fail("invalid_indicators", "indicators must be a JSON array")

    definitions = tuple(
        _parse_definition(value, l1b_columns=l1b_columns)
        for value in raw_definitions
    )
    codes = [definition.code for definition in definitions]
    if len(codes) != len(set(codes)):
        raise _fail("duplicate_indicator_code", "indicator codes must be unique")
    tables = [definition.table_name for definition in definitions]
    if len(tables) != len(set(tables)):
        raise _fail("duplicate_indicator_table", "indicator table names must be unique")
    return definitions


def load_indicator_map_for_connection(
    conn: sqlite3.Connection,
    path: Path | str = MAP_PATH,
) -> tuple[IndicatorDefinition, ...]:
    """Validate definitions against the schema of an already-open L1b."""
    tables = {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    columns = {
        table: {
            str(row[1])
            for row in conn.execute(f'PRAGMA table_info("{table}")')
        }
        for table in tables
    }
    return load_indicator_map(path, l1b_columns=columns)


def dispatch_formula(
    definition: IndicatorDefinition,
    inputs: Mapping[str, Quantity],
) -> FormulaResult:
    """Dispatch one validated definition through the static whitelist."""
    if set(inputs) != set(definition.inputs):
        raise _fail("formula_inputs_mismatch", f"inputs do not match {definition.code}")
    return FORMULA_WHITELIST[definition.formula](**inputs)
