"""Pure report-snapshot calculation context."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import cast

from mystock.domain.amounts import Quantity, parse_amount
from mystock.l2a.formulas._core import FormulaResult
from mystock.l2a.loader import (
    L1bSnapshot,
    ReferenceStore,
    ReportSnapshot,
)
from mystock.l2a.registry import IndicatorDefinition, dispatch_formula


@dataclass(frozen=True, slots=True)
class SnapshotValue:
    corp_code: str
    period_end: str
    reprt_code: str
    indicator_code: str
    table_name: str
    value_text: str | None
    status: str
    reason_code: str | None
    unit: str
    formula_inputs_json: str

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (
            self.corp_code,
            self.period_end,
            self.reprt_code,
            self.table_name,
        )

    @property
    def payload(self) -> tuple[str | None, str, str | None, str, str]:
        return (
            self.value_text,
            self.status,
            self.reason_code,
            self.unit,
            self.formula_inputs_json,
        )


def _plain_number(value: object) -> str:
    """Format an int/float database value without scientific notation."""
    if isinstance(value, float):
        text = f"{value:.10f}".rstrip("0").rstrip(".")
        return text if text not in {"", "-0"} else "0"
    return str(value)


def fallback_unit_of(report: ReportSnapshot) -> str:
    known_units = {
        str(row["currency"]).strip()
        for row in report.statements.values()
        if row.get("currency") is not None and str(row["currency"]).strip()
    }
    return next(iter(known_units)) if len(known_units) == 1 else "unknown"


def _resolve_reference(
    column: str,
    report: ReportSnapshot,
    reference: ReferenceStore,
) -> Quantity:
    if column == "risk_free":
        series = reference.rates.get("KTB10Y", ())
        value: Decimal | None = None
        if series:
            eligible = [(d, y) for d, y in series if d <= report.period_end]
            if eligible:
                value = parse_amount(_plain_number(eligible[-1][1]))
        if value is None:
            value = _latest_available(reference.risk_free, report.period_end, "ktb10y")
        return Quantity(value, "1")
    if column == "erp":
        value = _latest_available(reference.erp, report.period_end, "value")
        return Quantity(value, "1")
    if column == "marginal_tax_rate":
        return Quantity(_marginal_tax_rate(report, reference), "1")
    raise ValueError(f"unknown reference column: {column}")


def _latest_available(
    entries: tuple[Mapping[str, object], ...],
    period_end: str,
    field: str,
) -> Decimal | None:
    eligible = [
        entry
        for entry in entries
        if str(entry.get("available_at", "")) <= period_end
    ]
    if not eligible:
        return None
    latest = max(eligible, key=lambda entry: str(entry.get("available_at", "")))
    raw = latest.get(field)
    return None if raw is None else parse_amount(str(raw))


def _marginal_tax_rate(
    report: ReportSnapshot,
    reference: ReferenceStore,
) -> Decimal | None:
    years = reference.tax_brackets
    year = report.period_end[:4]
    key = year if year in years else max((y for y in years if y <= year), default=None)
    if key is None:
        return None
    brackets = cast(list[dict[str, object]], years[key]["brackets"])
    row = report.statements.get("fs_is")
    pbt_raw = None if row is None else row.get("profit_before_tax")
    if pbt_raw is None:
        top = brackets[-1]
        return parse_amount(str(top["rate"]))
    pbt = parse_amount(cast(int | str | Decimal, pbt_raw))
    for bracket in brackets:
        upper = bracket["upper_limit"]
        if upper is None or pbt <= parse_amount(str(upper)):
            return parse_amount(str(bracket["rate"]))
    return parse_amount(str(brackets[-1]["rate"]))


def _input_quantities(
    report: ReportSnapshot,
    definition: IndicatorDefinition,
    snapshot_reference: ReferenceStore,
) -> dict[str, Quantity]:
    fallback_unit = fallback_unit_of(report)
    inputs: dict[str, Quantity] = {}
    for variable, reference in definition.inputs.items():
        if reference.table == "market_cap_daily":
            cap_raw = report.market_cap.get(reference.column)
            inputs[variable] = Quantity(
                None if cap_raw is None else parse_amount(_plain_number(cap_raw)), "KRW"
            )
            continue
        if reference.table == "dividend":
            row = report.dividends.get(reference.stock_kind or "")
            dividend_raw = None if row is None else row.get(reference.column)
            inputs[variable] = Quantity(
                None if dividend_raw is None else parse_amount(_plain_number(dividend_raw)),
                "%",
            )
            continue
        if reference.table == "stock_beta":
            inputs[variable] = Quantity(
                None if report.beta is None else parse_amount(_plain_number(report.beta)),
                "1",
            )
            continue
        if reference.table == "_reference":
            inputs[variable] = _resolve_reference(reference.column, report, snapshot_reference)
            continue
        if reference.period == "prior_year":
            row = report.prior_statements.get(reference.table)
        else:
            row = report.statements.get(reference.table)
        if row is None:
            inputs[variable] = Quantity(None, fallback_unit)
            continue
        unit_value = row.get("currency")
        unit = (
            str(unit_value).strip()
            if unit_value is not None and str(unit_value).strip()
            else fallback_unit
        )
        raw_value = row.get(reference.column)
        value = (
            None
            if raw_value is None
            else parse_amount(cast(int | str | Decimal, raw_value))
        )
        inputs[variable] = Quantity(value, unit)
    return inputs


def _annual_basis_proven(
    report: ReportSnapshot,
    definition: IndicatorDefinition,
) -> bool:
    if report.period_months != 12:
        return False
    duration_tables = {
        reference.table
        for reference in definition.inputs.values()
        if reference.table in {"fs_is", "fs_cf"}
    }
    return all(
        report.statements.get(table, {}).get("period_months") == 12
        for table in duration_tables
    )


def _calculate(
    report: ReportSnapshot,
    definition: IndicatorDefinition,
    snapshot_reference: ReferenceStore,
) -> SnapshotValue:
    declared_unit = definition.unit if definition.unit != "input" else fallback_unit_of(report)
    inputs = _input_quantities(report, definition, snapshot_reference)
    formula_inputs_json = json.dumps(
        {name: quantity.to_json() for name, quantity in sorted(inputs.items())},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    if report.quarantine_reason is not None:
        result = FormulaResult(None, declared_unit, "invalid_input", report.quarantine_reason)
    elif definition.period_policy == "annual_only" and report.reprt_code != "11011":
        result = FormulaResult(None, declared_unit, "not_applicable", "interim_period")
    elif any(quantity.value is None for quantity in inputs.values()):
        result = dispatch_formula(definition, inputs)
    elif (
        definition.period_policy == "annual_only"
        and not _annual_basis_proven(report, definition)
    ):
        result = FormulaResult(
            None,
            declared_unit,
            "not_applicable",
            "annual_period_unproven",
        )
    else:
        result = dispatch_formula(definition, inputs)
    return SnapshotValue(
        corp_code=report.corp_code,
        period_end=report.period_end,
        reprt_code=report.reprt_code,
        indicator_code=definition.code,
        table_name=definition.table_name,
        value_text=result.value_text,
        status=result.status,
        reason_code=result.reason_code,
        unit=result.unit,
        formula_inputs_json=formula_inputs_json,
    )


def calculate_snapshot(
    snapshot: L1bSnapshot,
    definitions: tuple[IndicatorDefinition, ...],
) -> tuple[SnapshotValue, ...]:
    """Calculate every applicable report/indicator pair without database access.

    Annual-only indicators are computed for annual reports (11011) only;
    interim reports are outside their applicable universe and produce no rows.
    """
    return tuple(
        _calculate(report, definition, snapshot.reference)
        for report in snapshot.reports
        for definition in definitions
        if definition.period_policy != "annual_only" or report.reprt_code == "11011"
    )
