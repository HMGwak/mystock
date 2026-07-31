"""Piotroski F-score: 8 binary items over two consecutive annual periods (0-8).

The 8-condition logic lives entirely in this module (pure); only the generic
term-resolution semantics (term evaluation, prior-year window, result
assembly) and the referenced L2a ratio modules are imported.

v1 deviations from Piotroski's classic 9-item score, both deliberate:
- Leverage item proxy: the classic definition is long-term debt / total
  assets DECLINING. v1 has no long-term-debt canonical metric, so the proxy
  is total_liabilities/total_equity (= debt_to_equity_ratio) declining.
- Share-issuance item EXCLUDED: no shares-outstanding history exists (the
  market-data probe confirmed KRX-MARCAP listed-shares series start only at
  collection time), so the item could never be evaluated honestly. The score
  is therefore 0-8, not 0-9.

All-or-nothing: if any item is not ok, piotroski_f_score takes the FIRST
failing item's status/reason in the fixed item order below (comparison year
missing -> missing/missing_prior_period). Partial scores are never emitted.
financial sector: debt_to_equity_ratio/current_ratio are not_applicable, so
items 5/6 and the aggregate are not_applicable as well - the classic score
was never designed for banks/insurers.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Final

from mystock.compute.context import IndicatorContext, IndicatorResult
from mystock.compute.definitions import RatioDefinition
from mystock.compute.l2a.formula.statements.efficiency import asset_turnover_ratio
from mystock.compute.l2a.formula.statements.profitability import (
    gross_profit_margin,
    return_on_assets,
)
from mystock.compute.l2a.formula.statements.solvency import (
    current_ratio,
    debt_to_equity_ratio,
)
from mystock.compute.terms import (
    FORMULA_SET_VERSION,
    LAYER_L2A,
    PRIOR_GAP_MAX_DAYS,
    PRIOR_GAP_MIN_DAYS,
    REASON_MISSING_METRIC,
    REASON_MISSING_PRIOR_PERIOD,
    UNIT_BOOLEAN,
    UNIT_SCORE,
    IndicatorLayer,
    Term,
    TermValue,
    build_result,
    end_at_gap,
    eval_term,
)
from mystock.domain.identifiers import IndicatorStatus

F_SCORE_ITEM_CODES: Final[tuple[str, ...]] = (
    "f_roa_positive",
    "f_cfo_positive",
    "f_roa_improving",
    "f_cfo_above_net_income",
    "f_debt_ratio_declining",
    "f_current_ratio_improving",
    "f_gross_margin_improving",
    "f_asset_turnover_improving",
)


@dataclass(frozen=True)
class _Component:
    """One F-score ingredient: a ratio/level, or a binary item outcome."""

    value: Decimal | None
    status: IndicatorStatus
    reason_code: str | None
    evidence_ids: tuple[str, ...]


def _component_of(result: IndicatorResult) -> _Component:
    return _Component(result.value, result.status, result.reason_code, result.evidence_ids)


def _term_component(term: TermValue) -> _Component:
    return _Component(
        term.value,
        term.status,
        term.reason_code,
        tuple(sorted({o.receipt_no for o in term.evidence})),
    )


def _binary(component: _Component, test: Callable[[Decimal], bool]) -> _Component:
    """Map an ok component to 1/0; propagate any non-ok status unchanged."""
    if component.status != "ok":
        return _Component(None, component.status, component.reason_code, component.evidence_ids)
    assert component.value is not None  # status == "ok"
    return _Component(
        Decimal(1) if test(component.value) else Decimal(0), "ok", None, component.evidence_ids
    )


def _pair_item(
    current_ctx: IndicatorContext,
    prior_ctx: IndicatorContext | None,
    definition: RatioDefinition,
    *,
    improve: bool,
) -> _Component:
    """Binary item comparing a statements-layer ratio between the two periods."""
    current = _component_of(definition.compute(current_ctx))
    if current.status != "ok":
        return _Component(None, current.status, current.reason_code, current.evidence_ids)
    if prior_ctx is None:
        return _Component(None, "missing", REASON_MISSING_PRIOR_PERIOD, current.evidence_ids)
    prior = _component_of(definition.compute(prior_ctx))
    evidence_ids = tuple(sorted(set(current.evidence_ids) | set(prior.evidence_ids)))
    if prior.status != "ok":
        return _Component(None, prior.status, prior.reason_code, evidence_ids)
    assert current.value is not None and prior.value is not None
    better = current.value > prior.value if improve else current.value < prior.value
    return _Component(Decimal(1) if better else Decimal(0), "ok", None, evidence_ids)


def _cfo_above_net_income(cfo: _Component, net_income: _Component) -> _Component:
    """Binary item 4: operating CF exceeds net income (accrual quality)."""
    if cfo.status != "ok":
        return _Component(None, cfo.status, cfo.reason_code, cfo.evidence_ids)
    evidence_ids = tuple(sorted(set(cfo.evidence_ids) | set(net_income.evidence_ids)))
    if net_income.status != "ok":
        return _Component(None, net_income.status, net_income.reason_code, evidence_ids)
    assert cfo.value is not None and net_income.value is not None
    return _Component(
        Decimal(1) if cfo.value > net_income.value else Decimal(0), "ok", None, evidence_ids
    )


@dataclass(frozen=True)
class _FscoreInputs:
    """Shared evaluation of all 8 items for one company."""

    current_end: date | None
    items: tuple[_Component, ...]  # F_SCORE_ITEM_CODES order


def _fscore_inputs(context: IndicatorContext) -> _FscoreInputs:
    """Evaluate all 8 items; shared by the item definitions and the aggregate.

    current_end anchors on the latest ANNUAL FLOW period end (flows define
    fiscal years; a later quarter-end instant can never hijack the current
    year). prior_end is the latest period end of ANY observation 300-400 days
    before current_end - quarter (~92d) and half-year (~184d) instants cannot
    land in that window, so only the prior fiscal year end qualifies.
    """
    flow_ends = sorted({o.period_end for o in context.metrics if o.value_semantics == "annual"})
    if not flow_ends:
        missing = _Component(None, "missing", REASON_MISSING_METRIC, ())
        return _FscoreInputs(None, (missing,) * len(F_SCORE_ITEM_CODES))
    current_end = flow_ends[-1]
    current_ctx = replace(
        context, metrics=tuple(o for o in context.metrics if o.period_end <= current_end)
    )
    prior_end = end_at_gap(context.metrics, current_end, PRIOR_GAP_MIN_DAYS, PRIOR_GAP_MAX_DAYS)
    prior_ctx = (
        replace(context, metrics=tuple(o for o in context.metrics if o.period_end <= prior_end))
        if prior_end is not None
        else None
    )
    cfo = _term_component(eval_term(current_ctx, Term("operating_cash_flow", "flow_annual")))
    net_income = _term_component(eval_term(current_ctx, Term("net_income", "flow_annual")))
    items = (
        _binary(
            _component_of(return_on_assets.DEFINITION.compute(current_ctx)), lambda v: v > 0
        ),
        _binary(cfo, lambda v: v > 0),
        _pair_item(current_ctx, prior_ctx, return_on_assets.DEFINITION, improve=True),
        _cfo_above_net_income(cfo, net_income),
        _pair_item(current_ctx, prior_ctx, debt_to_equity_ratio.DEFINITION, improve=False),
        _pair_item(current_ctx, prior_ctx, current_ratio.DEFINITION, improve=True),
        _pair_item(current_ctx, prior_ctx, gross_profit_margin.DEFINITION, improve=True),
        _pair_item(current_ctx, prior_ctx, asset_turnover_ratio.DEFINITION, improve=True),
    )
    return _FscoreInputs(current_end, items)


@dataclass(frozen=True)
class PiotroskiItemDefinition:
    """One binary Piotroski item (value 1/0, unit "boolean").

    Emitted per item so the compute engine persists per-item evidence in
    input_refs_json; the aggregate piotroski_f_score can only carry the union.
    """

    code: str
    item_index: int
    version: str = FORMULA_SET_VERSION
    layer: IndicatorLayer = LAYER_L2A

    def compute(self, context: IndicatorContext) -> IndicatorResult:
        inputs = _fscore_inputs(context)
        item = inputs.items[self.item_index]
        return build_result(
            context,
            code=self.code,
            version=self.version,
            value=item.value if item.status == "ok" else None,
            unit=UNIT_BOOLEAN,
            status=item.status,
            reason_code=item.reason_code,
            evidence_ids=item.evidence_ids,
            effective_date=inputs.current_end,
        )


@dataclass(frozen=True)
class PiotroskiScoreDefinition:
    """Aggregate Piotroski F-score: sum of the 8 items (0-8, unit "score").

    All-or-nothing: the first non-ok item (F_SCORE_ITEM_CODES order)
    determines the score's status/reason - e.g. a missing comparison year ->
    missing/missing_prior_period. A partial score is never emitted.
    """

    code: str
    version: str = FORMULA_SET_VERSION
    layer: IndicatorLayer = LAYER_L2A

    def compute(self, context: IndicatorContext) -> IndicatorResult:
        inputs = _fscore_inputs(context)
        evidence_ids = tuple(sorted({ref for item in inputs.items for ref in item.evidence_ids}))
        for item in inputs.items:
            if item.status != "ok":
                return build_result(
                    context,
                    code=self.code,
                    version=self.version,
                    value=None,
                    unit=UNIT_SCORE,
                    status=item.status,
                    reason_code=item.reason_code,
                    evidence_ids=evidence_ids,
                    effective_date=inputs.current_end,
                )
        assert all(item.value is not None for item in inputs.items)  # all ok
        total = sum((item.value for item in inputs.items), Decimal(0))
        return build_result(
            context,
            code=self.code,
            version=self.version,
            value=total,
            unit=UNIT_SCORE,
            status="ok",
            reason_code=None,
            evidence_ids=evidence_ids,
            effective_date=inputs.current_end,
        )


ITEM_DEFINITIONS: Final[tuple[PiotroskiItemDefinition, ...]] = tuple(
    PiotroskiItemDefinition(code=code, item_index=index)
    for index, code in enumerate(F_SCORE_ITEM_CODES)
)

DEFINITION = PiotroskiScoreDefinition(code="piotroski_f_score")

compute = DEFINITION.compute
