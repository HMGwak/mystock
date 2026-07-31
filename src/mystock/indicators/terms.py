"""Shared term-resolution semantics engine for all indicator modules.

The per-indicator modules under indicators/l2a/ (and, later, indicators/l2b/)
contain ONLY each indicator's own formula wiring (which canonical metrics,
with which period semantics); everything about HOW a term is resolved against
snapshot-selected observations lives here, exactly once:

- term kinds: flow_annual (income/cash-flow annual columns), instant_current
  (latest balance-sheet instant), instant_average ((prior annual end +
  current annual end) / 2, prior end = the instant 300-400 days before the
  current end, so quarter ~92d / half-year ~184d instants can never qualify);
- prior-period lookup windows (YoY 300-400d, CAGR years*365 +- 45d) and
  full-year duration compatibility (+-3 days; unknown duration fails closed);
- the zero/missing policy: missing is never coerced to zero, denominator 0 ->
  missing/zero_denominator, negative denominator -> invalid_input/
  negative_denominator (valuation multiples deliberately map BOTH to missing
  - negative earnings/equity are legitimate economic states);
- the status taxonomy (ok/missing/invalid_input/not_applicable) and stable
  reason codes persisted in l2_indicator_value.reason_code;
- IndicatorResult assembly with the provenance doctrine (evidence receipt
  ids, effective_date fallback chain).

No DB, network, clock, or file IO anywhere in this module.

Conventions:
- Values are dimensionless fractions (unit "ratio"): 0.15 means 15%.
- Two observations claiming different values for one metric and period end
  -> invalid_input/conflicting_values; never a silent pick.
- sector=financial (KSIC 64-66) -> debt_to_equity_ratio, current_ratio and
  interest_coverage_ratio are not_applicable (dedicated definitions are v2).
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final, Literal

from mystock.domain.identifiers import IndicatorStatus
from mystock.indicators.accounts import CanonicalMetric
from mystock.indicators.models import (
    IndicatorContext,
    IndicatorResult,
    MetricObservation,
)
from mystock.reference.sectors import classify_sector

FORMULA_SET_VERSION: Final = "1"
BASIS_ANNUAL: Final = "annual"
UNIT_RATIO: Final = "ratio"
UNIT_SCORE: Final = "score"
UNIT_BOOLEAN: Final = "boolean"

# L2a/L2b split by input source, not by formula family:
# - "l2a": first-order indicators derived from L1b facts (financial statements
#   AND market observations already normalized into L1b — including price_to_*).
# - "l2b": second-order / non-L1b inputs (derivatives of L2 indicators, external
#   series, etc.). Empty in v1; reserved package under indicators/l2b/.
IndicatorLayer = Literal["l2a", "l2b"]
LAYER_L2A: Final[IndicatorLayer] = "l2a"
LAYER_L2B: Final[IndicatorLayer] = "l2b"

# Stable reason codes persisted in l2_indicator_value.reason_code.
REASON_MISSING_METRIC: Final = "missing_metric"
REASON_MISSING_PRIOR_PERIOD: Final = "missing_prior_period"
REASON_ZERO_DENOMINATOR: Final = "zero_denominator"
REASON_NEGATIVE_DENOMINATOR: Final = "negative_denominator"
REASON_CONFLICTING_VALUES: Final = "conflicting_values"
REASON_NOT_APPLICABLE_SECTOR: Final = "not_applicable_sector"
REASON_INCOMPATIBLE_DURATION: Final = "incompatible_duration"
REASON_MISSING_MARKET_DATA: Final = "missing_market_data"
REASON_INVALID_MARKET_CAP: Final = "invalid_market_cap"
REASON_NEGATIVE_FLOW_VALUE: Final = "negative_flow_value"

# A fiscal year is 365/366 days; this window tolerates fiscal-month changes
# while excluding quarterly (~92d) and semiannual (~184d) instants.
PRIOR_GAP_MIN_DAYS: Final = 300
PRIOR_GAP_MAX_DAYS: Final = 400

# YoY/CAGR compare full-year periods only: a leap year shifts a fiscal-year
# duration by one day; anything more is a fiscal-month change (transition
# period) and makes the comparison invalid.
DURATION_TOLERANCE_DAYS: Final = 3
# An N-year span is N*365 plus at most one leap day per 4 years; +-45 days
# tolerates fiscal-month shifts while keeping adjacent-year flows (gaps of
# ~365/730 days) far outside the window.
CAGR_GAP_MARGIN_DAYS: Final = 45

TermKind = Literal["flow_annual", "instant_current", "instant_average"]


@dataclass(frozen=True)
class Term:
    """One input term: which canonical metric, and how to pick its value."""

    metric: CanonicalMetric
    kind: TermKind


@dataclass(frozen=True)
class TermValue:
    """Outcome of evaluating a term: a value + evidence, or a non-ok status."""

    value: Decimal | None
    status: IndicatorStatus
    reason_code: str | None
    evidence: tuple[MetricObservation, ...]


def pick(
    observations: tuple[MetricObservation, ...], period_end: date
) -> tuple[MetricObservation | None, str | None]:
    """Pick the observation at ``period_end``; conflict on differing values."""
    at_date = [o for o in observations if o.period_end == period_end]
    if not at_date:
        return None, None
    if len({o.value for o in at_date}) > 1:
        return None, REASON_CONFLICTING_VALUES
    return at_date[0], None


def eval_term(context: IndicatorContext, term: Term) -> TermValue:
    """Resolve one term against the context's metric observations."""
    semantics = "annual" if term.kind == "flow_annual" else "instant"
    observations = tuple(
        o for o in context.metrics if o.metric == term.metric and o.value_semantics == semantics
    )
    if not observations:
        return TermValue(None, "missing", REASON_MISSING_METRIC, ())
    current_end = max(o.period_end for o in observations)
    current, reason = pick(observations, current_end)
    if current is None:
        return TermValue(None, "invalid_input", reason, ())
    if term.kind != "instant_average":
        return TermValue(current.value, "ok", None, (current,))

    prior_ends = {
        o.period_end
        for o in observations
        if PRIOR_GAP_MIN_DAYS <= (current_end - o.period_end).days <= PRIOR_GAP_MAX_DAYS
    }
    if not prior_ends:
        # Prior annual end balance is required for the average; never assume
        # the current balance stands alone, never substitute zero.
        return TermValue(None, "missing", REASON_MISSING_PRIOR_PERIOD, (current,))
    prior, reason = pick(observations, max(prior_ends))
    if prior is None:
        return TermValue(None, "invalid_input", reason, (current,))
    average = (prior.value + current.value) / 2  # exact in Decimal (halving)
    return TermValue(average, "ok", None, (prior, current))


def annual_flows(
    context: IndicatorContext, metric: CanonicalMetric
) -> tuple[MetricObservation, ...]:
    """All annual flow observations of one metric (quarter/ytd never used)."""
    return tuple(
        o for o in context.metrics if o.metric == metric and o.value_semantics == "annual"
    )


def end_at_gap(
    observations: tuple[MetricObservation, ...],
    current_end: date,
    min_gap_days: int,
    max_gap_days: int,
) -> date | None:
    """Latest period end in [min_gap, max_gap] days before ``current_end``."""
    ends = {
        o.period_end
        for o in observations
        if min_gap_days <= (current_end - o.period_end).days <= max_gap_days
    }
    return max(ends) if ends else None


def duration_days(observation: MetricObservation) -> int | None:
    if observation.period_start is None:
        return None
    return (observation.period_end - observation.period_start).days


def durations_compatible(current: MetricObservation, prior: MetricObservation) -> bool:
    """Both periods full-year within tolerance; unknown duration fails closed."""
    current_days = duration_days(current)
    prior_days = duration_days(prior)
    if current_days is None or prior_days is None:
        # Cannot prove full-year comparability -> treat as incompatible.
        return False
    return abs(current_days - prior_days) <= DURATION_TOLERANCE_DAYS


def build_result(
    context: IndicatorContext,
    *,
    code: str,
    version: str,
    value: Decimal | None,
    unit: str,
    status: IndicatorStatus,
    reason_code: str | None,
    evidence: tuple[MetricObservation, ...] = (),
    evidence_ids: tuple[str, ...] | None = None,
    metrics: tuple[CanonicalMetric, ...] = (),
    effective_date: date | None = None,
) -> IndicatorResult:
    """Assemble an IndicatorResult with the shared provenance doctrine.

    ``evidence_ids`` default to the distinct receipt numbers of ``evidence``;
    Piotroski items pass pre-collected receipt ids instead. ``effective_date``
    defaults to the latest evidence period end, then the latest period end of
    ``metrics``, then the snapshot date.
    """
    if evidence_ids is None:
        evidence_ids = tuple(sorted({o.receipt_no for o in evidence}))
    if effective_date is None:
        if evidence:
            effective_date = max(o.period_end for o in evidence)
        else:
            relevant = [o for o in context.metrics if o.metric in metrics]
            effective_date = (
                max(o.period_end for o in relevant)
                if relevant
                else context.snapshot.available_as_of.date()
            )
    return IndicatorResult(
        subject=context.subject,
        code=code,
        formula_version=version,
        effective_date=effective_date,
        basis=BASIS_ANNUAL,
        value=value,
        unit=unit,
        status=status,
        reason_code=reason_code,
        evidence_ids=evidence_ids,
    )


# ---------------------------------------------------------------------------
# Shared formula shapes. Each per-indicator module instantiates exactly one of
# these with its own code/terms; the shapes themselves are the semantics
# engine and are never duplicated in the indicator modules.
# ---------------------------------------------------------------------------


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


# Re-exported for the FCF/Piotroski modules: sector gating and dataclass
# replace are part of the shared semantics surface.
__all__ = [
    "CAGR_GAP_MARGIN_DAYS",
    "DURATION_TOLERANCE_DAYS",
    "PRIOR_GAP_MAX_DAYS",
    "PRIOR_GAP_MIN_DAYS",
    "BASIS_ANNUAL",
    "FORMULA_SET_VERSION",
    "UNIT_BOOLEAN",
    "UNIT_RATIO",
    "UNIT_SCORE",
    "CagrDefinition",
    "CashLevelDefinition",
    "GrowthDefinition",
    "RatioDefinition",
    "Term",
    "TermValue",
    "ValuationDefinition",
    "annual_flows",
    "build_result",
    "durations_compatible",
    "end_at_gap",
    "eval_term",
    "pick",
]
