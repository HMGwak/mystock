"""Free cash flow = operating cash flow - PP&E acquisition outflow, latest annual period.

purchase_of_property_plant_and_equipment sign rule: DART cash-flow statements
record 유형자산의 취득 (PP&E acquisition) as a NEGATIVE investing outflow, so
the outflow is abs(raw) and either raw sign yields the same FCF. The raw sign
is verified with a log: every computation logs the raw value at DEBUG, and a
POSITIVE raw value (convention broken, or a disposal row) is logged at INFO
for operator review - abs() is still applied, never a silent guess. The PP&E
acquisition must share operating CF's period end (they are one CF statement).
financial sector -> not_applicable: capex is not meaningful for banks/insurers
and v1 deliberately defines no arbitrary FCF for them.

Pure calculator: term resolution and result assembly come from
indicators/terms.py; only the FCF-specific sign logic lives here.
"""

import logging
from dataclasses import dataclass
from decimal import Decimal

from mystock.domain.identifiers import IndicatorStatus
from mystock.indicators.accounts import classify_sector
from mystock.indicators.models import IndicatorContext, IndicatorResult, MetricObservation
from mystock.indicators.terms import (
    FORMULA_SET_VERSION,
    LAYER_STATEMENTS,
    REASON_MISSING_METRIC,
    REASON_NOT_APPLICABLE_SECTOR,
    IndicatorLayer,
    Term,
    annual_flows,
    build_result,
    pick,
)

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FcfDefinition:
    """FCF indicator definition (see module docstring for the sign doctrine)."""

    code: str
    version: str = FORMULA_SET_VERSION
    layer: IndicatorLayer = LAYER_STATEMENTS

    @property
    def terms(self) -> tuple[Term, ...]:
        return (
            Term("operating_cash_flow", "flow_annual"),
            Term("purchase_of_property_plant_and_equipment", "flow_annual"),
        )

    def compute(self, context: IndicatorContext) -> IndicatorResult:
        def result(
            value: Decimal | None,
            status: IndicatorStatus,
            reason_code: str | None,
            evidence: tuple[MetricObservation, ...] = (),
            unit: str = "",
        ) -> IndicatorResult:
            return build_result(
                context,
                code=self.code,
                version=self.version,
                value=value,
                unit=unit,
                status=status,
                reason_code=reason_code,
                evidence=evidence,
                metrics=("operating_cash_flow", "purchase_of_property_plant_and_equipment"),
            )

        if classify_sector(context.industry_code) == "financial":
            return result(None, "not_applicable", REASON_NOT_APPLICABLE_SECTOR)
        cfo_flows = annual_flows(context, "operating_cash_flow")
        if not cfo_flows:
            return result(None, "missing", REASON_MISSING_METRIC)
        current_end = max(o.period_end for o in cfo_flows)
        cfo, reason = pick(cfo_flows, current_end)
        if cfo is None:
            return result(None, "invalid_input", reason)
        capex, reason = pick(
            annual_flows(context, "purchase_of_property_plant_and_equipment"), current_end
        )
        if capex is None:
            if reason is not None:  # conflicting PP&E acquisition values for the period
                return result(None, "invalid_input", reason, (cfo,))
            return result(None, "missing", REASON_MISSING_METRIC, (cfo,))
        _logger.debug(
            "free_cash_flow capex raw sign check: subject=%r receipt=%s raw=%s",
            context.subject,
            capex.receipt_no,
            capex.value,
        )
        if capex.value > 0:
            _logger.info(
                "purchase_of_property_plant_and_equipment raw value positive "
                "(expected a negative outflow); abs() applied: "
                "subject=%r receipt=%s raw=%s",
                context.subject,
                capex.receipt_no,
                capex.value,
            )
        return result(cfo.value - abs(capex.value), "ok", None, (capex, cfo), cfo.currency)


DEFINITION = FcfDefinition(code="free_cash_flow")

compute = DEFINITION.compute
