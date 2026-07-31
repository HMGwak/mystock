"""Shared formula shapes built on the term-resolution engine in compute/terms.py.

Each per-indicator module under compute/l2a/formula/ (and, later,
compute/l2b/) instantiates exactly one of these five dataclasses with its own
code/terms; the shapes themselves are the semantics engine and are never
duplicated in the indicator modules:

- RatioDefinition: numerator term / denominator term (zero/negative
  denominator policy, optional financial-sector not_applicable gate).
- GrowthDefinition: YoY growth of an annual flow.
- CagrDefinition: compound annual growth rate of an annual flow over N years.
- CashLevelDefinition: latest annual cash-flow level, passed through as-is
  (not a ratio).
- ValuationDefinition: latest market cap / latest annual denominator
  (CURRENT point-in-time only; DELIBERATELY different zero/negative
  denominator policy from ordinary ratios - see the class docstring).

Term evaluation, prior-period lookup, duration compatibility, and
IndicatorResult assembly all come from compute/terms.py; this module adds no
new resolution semantics of its own.

No DB, network, clock, or file IO anywhere in this module.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from mystock.compute.account_mapping import CanonicalMetric
from mystock.compute.context import IndicatorContext, IndicatorResult, MetricObservation
from mystock.compute.terms import (
    BASIS_ANNUAL,
    CAGR_GAP_MARGIN_DAYS,
    FORMULA_SET_VERSION,
    LAYER_L2A,
    PRIOR_GAP_MAX_DAYS,
    PRIOR_GAP_MIN_DAYS,
    REASON_CONFLICTING_VALUES,
    REASON_INCOMPATIBLE_DURATION,
    REASON_INVALID_MARKET_CAP,
    REASON_MISSING_MARKET_DATA,
    REASON_MISSING_METRIC,
    REASON_MISSING_PRIOR_PERIOD,
    REASON_NEGATIVE_DENOMINATOR,
    REASON_NEGATIVE_FLOW_VALUE,
    REASON_NOT_APPLICABLE_SECTOR,
    REASON_ZERO_DENOMINATOR,
    UNIT_RATIO,
    IndicatorLayer,
    Term,
    annual_flows,
    build_result,
    durations_compatible,
    end_at_gap,
    eval_term,
    pick,
)
from mystock.domain.identifiers import IndicatorStatus
from mystock.reference.sectors import classify_sector


@dataclass(frozen=True)
class RatioDefinition:
    """Ratio indicator: code = numerator term / denominator term."""

    code: str
    numerator: Term
    denominator: Term
    financial_applicable: bool = True
    version: str = FORMULA_SET_VERSION
    layer: IndicatorLayer = LAYER_L2A

    @property
    def terms(self) -> tuple[Term, ...]:
        return (self.numerator, self.denominator)

    def compute(self, context: IndicatorContext) -> IndicatorResult:
        if (
            not self.financial_applicable
            and classify_sector(context.industry_code) == "financial"
        ):
            return self._result(context, None, "not_applicable", REASON_NOT_APPLICABLE_SECTOR, ())

        numerator = eval_term(context, self.numerator)
        if numerator.status != "ok":
            return self._result(
                context, None, numerator.status, numerator.reason_code, numerator.evidence
            )
        denominator = eval_term(context, self.denominator)
        if denominator.status != "ok":
            return self._result(
                context, None, denominator.status, denominator.reason_code, denominator.evidence
            )
        evidence = numerator.evidence + denominator.evidence
        assert numerator.value is not None and denominator.value is not None  # status == "ok"
        if denominator.value == 0:
            return self._result(context, None, "missing", REASON_ZERO_DENOMINATOR, evidence)
        if denominator.value < 0:
            return self._result(
                context, None, "invalid_input", REASON_NEGATIVE_DENOMINATOR, evidence
            )
        return self._result(context, numerator.value / denominator.value, "ok", None, evidence)

    def _result(
        self,
        context: IndicatorContext,
        value: Decimal | None,
        status: IndicatorStatus,
        reason_code: str | None,
        evidence: tuple[MetricObservation, ...],
    ) -> IndicatorResult:
        return IndicatorResult(
            subject=context.subject,
            code=self.code,
            formula_version=self.version,
            effective_date=self._effective_date(context, evidence),
            basis=BASIS_ANNUAL,
            value=value,
            unit=UNIT_RATIO,
            status=status,
            reason_code=reason_code,
            evidence_ids=tuple(sorted({o.receipt_no for o in evidence})),
        )

    def _effective_date(
        self, context: IndicatorContext, evidence: tuple[MetricObservation, ...]
    ) -> date:
        """Fiscal year end the value describes; snapshot date if unknowable."""
        if evidence:
            return max(o.period_end for o in evidence)
        relevant = [
            o
            for o in context.metrics
            if o.metric in (self.numerator.metric, self.denominator.metric)
        ]
        if relevant:
            return max(o.period_end for o in relevant)
        return context.snapshot.available_as_of.date()


@dataclass(frozen=True)
class GrowthDefinition:
    """YoY growth of an annual flow: (current - prior) / prior.

    prior = the annual flow whose period end is 300-400 days before the
    current end (the same annual period one year earlier; quarter/half-year
    ends can never land in that window, and a fiscal-month change pushes the
    previous end outside it -> missing/missing_prior_period). Duration
    compatibility: both periods must be full-year durations within
    DURATION_TOLERANCE_DAYS of each other - a short/long transition period
    (fiscal-month change) -> missing/incompatible_duration, never a naive
    comparison. prior == 0 -> missing/zero_denominator; prior < 0 ->
    invalid_input/negative_denominator (growth against a loss-making base
    flips the sign and is not meaningful).
    """

    code: str
    metric: CanonicalMetric
    version: str = FORMULA_SET_VERSION
    layer: IndicatorLayer = LAYER_L2A

    @property
    def terms(self) -> tuple[Term, ...]:
        return (Term(self.metric, "flow_annual"),)

    def compute(self, context: IndicatorContext) -> IndicatorResult:
        def result(
            value: Decimal | None,
            status: IndicatorStatus,
            reason_code: str | None,
            evidence: tuple[MetricObservation, ...] = (),
        ) -> IndicatorResult:
            return build_result(
                context,
                code=self.code,
                version=self.version,
                value=value,
                unit=UNIT_RATIO,
                status=status,
                reason_code=reason_code,
                evidence=evidence,
                metrics=(self.metric,),
            )

        flows = annual_flows(context, self.metric)
        if not flows:
            return result(None, "missing", REASON_MISSING_METRIC)
        current, reason = pick(flows, max(o.period_end for o in flows))
        if current is None:
            return result(None, "invalid_input", reason)
        prior_end = end_at_gap(flows, current.period_end, PRIOR_GAP_MIN_DAYS, PRIOR_GAP_MAX_DAYS)
        if prior_end is None:
            return result(None, "missing", REASON_MISSING_PRIOR_PERIOD, (current,))
        prior, reason = pick(flows, prior_end)
        if prior is None:
            return result(None, "invalid_input", reason, (current,))
        evidence = (prior, current)
        if not durations_compatible(current, prior):
            return result(None, "missing", REASON_INCOMPATIBLE_DURATION, evidence)
        if prior.value == 0:
            return result(None, "missing", REASON_ZERO_DENOMINATOR, evidence)
        if prior.value < 0:
            return result(None, "invalid_input", REASON_NEGATIVE_DENOMINATOR, evidence)
        return result((current.value - prior.value) / prior.value, "ok", None, evidence)


@dataclass(frozen=True)
class CagrDefinition:
    """Compound annual growth rate: (current / base) ** (1 / years) - 1.

    base = the annual flow ~years*365 days before the current end (window of
    CAGR_GAP_MARGIN_DAYS; adjacent-year flows can never intrude). Same
    duration-compatibility rule as YoY. base == 0 -> missing/zero_denominator,
    base < 0 -> invalid_input/negative_denominator, current < 0 ->
    invalid_input/negative_flow_value (a negative flow such as negative
    revenue is malformed AND would make the fractional power undefined - it
    must never reach Decimal.__pow__ as decimal.InvalidOperation).
    current == 0 yields exactly -1 (total decline), which is well-defined.
    """

    code: str
    metric: CanonicalMetric
    years: int
    version: str = FORMULA_SET_VERSION
    layer: IndicatorLayer = LAYER_L2A

    @property
    def terms(self) -> tuple[Term, ...]:
        return (Term(self.metric, "flow_annual"),)

    def compute(self, context: IndicatorContext) -> IndicatorResult:
        def result(
            value: Decimal | None,
            status: IndicatorStatus,
            reason_code: str | None,
            evidence: tuple[MetricObservation, ...] = (),
        ) -> IndicatorResult:
            return build_result(
                context,
                code=self.code,
                version=self.version,
                value=value,
                unit=UNIT_RATIO,
                status=status,
                reason_code=reason_code,
                evidence=evidence,
                metrics=(self.metric,),
            )

        flows = annual_flows(context, self.metric)
        if not flows:
            return result(None, "missing", REASON_MISSING_METRIC)
        current, reason = pick(flows, max(o.period_end for o in flows))
        if current is None:
            return result(None, "invalid_input", reason)
        base_end = end_at_gap(
            flows,
            current.period_end,
            self.years * 365 - CAGR_GAP_MARGIN_DAYS,
            self.years * 365 + CAGR_GAP_MARGIN_DAYS,
        )
        if base_end is None:
            return result(None, "missing", REASON_MISSING_PRIOR_PERIOD, (current,))
        base, reason = pick(flows, base_end)
        if base is None:
            return result(None, "invalid_input", reason, (current,))
        evidence = (base, current)
        if not durations_compatible(current, base):
            return result(None, "missing", REASON_INCOMPATIBLE_DURATION, evidence)
        if base.value == 0:
            return result(None, "missing", REASON_ZERO_DENOMINATOR, evidence)
        if base.value < 0:
            return result(None, "invalid_input", REASON_NEGATIVE_DENOMINATOR, evidence)
        if current.value < 0:
            return result(None, "invalid_input", REASON_NEGATIVE_FLOW_VALUE, evidence)
        ratio = current.value / base.value
        return result(ratio ** (Decimal(1) / self.years) - 1, "ok", None, evidence)


@dataclass(frozen=True)
class CashLevelDefinition:
    """Latest annual cash-flow level, passed through in statement currency.

    Not a ratio: the value is the reported amount (may be negative). unit is
    the observation's currency ("" when there is no observation to take it
    from - a missing result carries no amount and no currency).
    """

    code: str
    metric: CanonicalMetric
    version: str = FORMULA_SET_VERSION
    layer: IndicatorLayer = LAYER_L2A

    @property
    def terms(self) -> tuple[Term, ...]:
        return (Term(self.metric, "flow_annual"),)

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
                metrics=(self.metric,),
            )

        flows = annual_flows(context, self.metric)
        if not flows:
            return result(None, "missing", REASON_MISSING_METRIC)
        current, reason = pick(flows, max(o.period_end for o in flows))
        if current is None:
            return result(None, "invalid_input", reason)
        return result(current.value, "ok", None, (current,), current.currency)


@dataclass(frozen=True)
class ValuationDefinition:
    """Latest market cap / latest annual denominator - CURRENT point-in-time only.

    Numerator: the latest l1b_price_daily marcap (KRX-backed; rows without a
    marcap are skipped; close x shares back-computation is forbidden). The
    numerator is the LATEST marcap on or before the snapshot as-of among
    points supplied in the context. Two different marcaps on one trade date ->
    invalid_input/conflicting_values; marcap <= 0 ->
    invalid_input/invalid_market_cap (a listed company's market cap cannot be
    non-positive; that row is malformed).
    Denominator policy per plan todo 12 (DELIBERATELY different from ordinary
    L2a ratios): denominator == 0 OR < 0 -> status "missing"
    (zero/negative_denominator). Negative earnings or equity are legitimate
    economic states that make the multiple meaningless; they are not malformed
    input. Flow denominators use the latest ANNUAL flow; equity uses the
    latest instant balance (a balance is a balance at any fiscal date).
    effective_date is the marcap trade date: that is what the value describes.
    Layer is L2a: numerator and denominator both come from L1b facts.
    """

    code: str
    denominator: Term
    version: str = FORMULA_SET_VERSION
    layer: IndicatorLayer = LAYER_L2A

    @property
    def terms(self) -> tuple[Term, ...]:
        return (self.denominator,)

    def compute(self, context: IndicatorContext) -> IndicatorResult:
        def result(
            value: Decimal | None,
            status: IndicatorStatus,
            reason_code: str | None,
            evidence: tuple[MetricObservation, ...] = (),
            effective_date: date | None = None,
        ) -> IndicatorResult:
            return build_result(
                context,
                code=self.code,
                version=self.version,
                value=value,
                unit=UNIT_RATIO,
                status=status,
                reason_code=reason_code,
                evidence=evidence,
                metrics=(self.denominator.metric,),
                effective_date=effective_date,
            )

        points = [p for p in context.market if p.market_cap is not None]
        if not points:
            return result(None, "missing", REASON_MISSING_MARKET_DATA)
        trade_date = max(p.trade_date for p in points)
        caps = {p.market_cap for p in points if p.trade_date == trade_date}
        if len(caps) > 1:
            return result(None, "invalid_input", REASON_CONFLICTING_VALUES, (), trade_date)
        market_cap = caps.pop()
        assert market_cap is not None  # points were filtered on market_cap
        if market_cap <= 0:
            return result(None, "invalid_input", REASON_INVALID_MARKET_CAP, (), trade_date)
        denominator = eval_term(context, self.denominator)
        if denominator.status != "ok":
            return result(
                None,
                denominator.status,
                denominator.reason_code,
                denominator.evidence,
                trade_date,
            )
        assert denominator.value is not None  # status == "ok"
        if denominator.value == 0:
            return result(
                None, "missing", REASON_ZERO_DENOMINATOR, denominator.evidence, trade_date
            )
        if denominator.value < 0:
            return result(
                None, "missing", REASON_NEGATIVE_DENOMINATOR, denominator.evidence, trade_date
            )
        return result(
            market_cap / denominator.value, "ok", None, denominator.evidence, trade_date
        )


__all__ = [
    "CagrDefinition",
    "CashLevelDefinition",
    "GrowthDefinition",
    "RatioDefinition",
    "ValuationDefinition",
]
