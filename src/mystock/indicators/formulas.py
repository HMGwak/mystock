"""Formula catalogs A and B - ANNUAL basis only.

Catalog A (plan todo 11): profitability, stability, turnover.
Catalog B (plan todo 12): growth, cash flow, valuation, Piotroski F-score.
Both catalogs are ONE formula set: they share FORMULA_SET_VERSION "1" and are
published together per compute_run.

Every definition is a pure IndicatorDefinition implementation: IndicatorContext
in, IndicatorResult out, Decimal arithmetic, no DB/network/clock/global state
(the single side effect is FcfDefinition's purchase_of_property_plant_and_equipment
sign-verification logging,
which is never an input to any computation). Quarterly and TTM bases are v2,
as is any sector-specific map.

Conventions:
- Values are dimensionless fractions (unit "ratio"): 0.15 means 15%.
- Flow terms (income statement) select value_semantics="annual" observations
  (사업보고서 당기/전기 columns); stock terms (balance sheet) select
  value_semantics="instant". Quarter/ytd observations are never consumed.
- Averages are (prior annual end + current annual end) / 2. The prior annual
  end is the instant observation 300-400 days before the current end, so a
  quarter-end instant (gap ~92 days) or half-year instant (~184 days) can
  never be picked. No usable prior -> missing/missing_prior_period.
- Denominator 0 -> missing/zero_denominator; a negative denominator (e.g.
  negative equity, negative revenue) is malformed input ->
  invalid_input/negative_denominator. Zero is NEVER substituted for missing.
- sector=financial (KSIC 64-66) -> debt_to_equity_ratio, current_ratio and
  interest_coverage_ratio are not_applicable: banks/insurers need dedicated
  definitions (v2), and industrial ratios must not penalize them as missing.
- Two observations claiming different values for one metric and period end
  (e.g. a restated duplicate leaking through snapshot selection) ->
  invalid_input/conflicting_values; never a silent pick.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Final, Literal

from mystock.domain.identifiers import IndicatorStatus
from mystock.indicators.accounts import CanonicalMetric, classify_sector
from mystock.indicators.models import (
    IndicatorContext,
    IndicatorDefinition,
    IndicatorResult,
    MetricObservation,
)

FORMULA_SET_VERSION: Final = "1"
BASIS_ANNUAL: Final = "annual"
UNIT_RATIO: Final = "ratio"

# L2a/L2b split: "statements" (Layer 2a) indicators are derived purely from
# parsed financial statements; "market" (Layer 2b) indicators couple in market
# data (market cap). The market layer is deferred - see README.
IndicatorLayer = Literal["statements", "market"]
LAYER_STATEMENTS: Final[IndicatorLayer] = "statements"
LAYER_MARKET: Final[IndicatorLayer] = "market"

# Stable reason codes persisted in indicator_value.reason_code.
REASON_MISSING_METRIC: Final = "missing_metric"
REASON_MISSING_PRIOR_PERIOD: Final = "missing_prior_period"
REASON_ZERO_DENOMINATOR: Final = "zero_denominator"
REASON_NEGATIVE_DENOMINATOR: Final = "negative_denominator"
REASON_CONFLICTING_VALUES: Final = "conflicting_values"
REASON_NOT_APPLICABLE_SECTOR: Final = "not_applicable_sector"

# A fiscal year is 365/366 days; this window tolerates fiscal-month changes
# while excluding quarterly (~92d) and semiannual (~184d) instants.
_PRIOR_GAP_MIN_DAYS: Final = 300
_PRIOR_GAP_MAX_DAYS: Final = 400

_TermKind = Literal["flow_annual", "instant_current", "instant_average"]


@dataclass(frozen=True)
class _Term:
    """One side of a ratio: which metric, and how to pick its value."""

    metric: CanonicalMetric
    kind: _TermKind


@dataclass(frozen=True)
class _TermValue:
    """Outcome of evaluating a term: a value + evidence, or a non-ok status."""

    value: Decimal | None
    status: IndicatorStatus
    reason_code: str | None
    evidence: tuple[MetricObservation, ...]


def _pick(
    observations: tuple[MetricObservation, ...], period_end: date
) -> tuple[MetricObservation | None, str | None]:
    """Pick the observation at ``period_end``; conflict on differing values."""
    at_date = [o for o in observations if o.period_end == period_end]
    if not at_date:
        return None, None
    if len({o.value for o in at_date}) > 1:
        return None, REASON_CONFLICTING_VALUES
    return at_date[0], None


def _eval_term(context: IndicatorContext, term: _Term) -> _TermValue:
    """Resolve one term against the context's metric observations."""
    semantics = "annual" if term.kind == "flow_annual" else "instant"
    observations = tuple(
        o for o in context.metrics if o.metric == term.metric and o.value_semantics == semantics
    )
    if not observations:
        return _TermValue(None, "missing", REASON_MISSING_METRIC, ())
    current_end = max(o.period_end for o in observations)
    current, reason = _pick(observations, current_end)
    if current is None:
        return _TermValue(None, "invalid_input", reason, ())
    if term.kind != "instant_average":
        return _TermValue(current.value, "ok", None, (current,))

    prior_ends = {
        o.period_end
        for o in observations
        if _PRIOR_GAP_MIN_DAYS <= (current_end - o.period_end).days <= _PRIOR_GAP_MAX_DAYS
    }
    if not prior_ends:
        # Prior annual end balance is required for the average; never assume
        # the current balance stands alone, never substitute zero.
        return _TermValue(None, "missing", REASON_MISSING_PRIOR_PERIOD, (current,))
    prior, reason = _pick(observations, max(prior_ends))
    if prior is None:
        return _TermValue(None, "invalid_input", reason, (current,))
    average = (prior.value + current.value) / 2  # exact in Decimal (halving)
    return _TermValue(average, "ok", None, (prior, current))


@dataclass(frozen=True)
class RatioDefinition:
    """Catalog-A indicator: code = numerator term / denominator term."""

    code: str
    numerator: _Term
    denominator: _Term
    financial_applicable: bool = True
    version: str = FORMULA_SET_VERSION
    layer: IndicatorLayer = LAYER_STATEMENTS

    def compute(self, context: IndicatorContext) -> IndicatorResult:
        if (
            not self.financial_applicable
            and classify_sector(context.industry_code) == "financial"
        ):
            return self._result(context, None, "not_applicable", REASON_NOT_APPLICABLE_SECTOR, ())

        numerator = _eval_term(context, self.numerator)
        if numerator.status != "ok":
            return self._result(
                context, None, numerator.status, numerator.reason_code, numerator.evidence
            )
        denominator = _eval_term(context, self.denominator)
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


# Catalog A (plan todo 11). All annual basis; all values unit "ratio".
CATALOG_A: Final[tuple[RatioDefinition, ...]] = (
    # 당기순이익 / 평균자본
    RatioDefinition(
        code="return_on_equity",
        numerator=_Term("net_income", "flow_annual"),
        denominator=_Term("total_equity", "instant_average"),
    ),
    # 당기순이익 / 평균자산
    RatioDefinition(
        code="return_on_assets",
        numerator=_Term("net_income", "flow_annual"),
        denominator=_Term("total_assets", "instant_average"),
    ),
    # 영업이익 / 매출액
    RatioDefinition(
        code="operating_profit_margin",
        numerator=_Term("operating_profit", "flow_annual"),
        denominator=_Term("revenue", "flow_annual"),
    ),
    # 당기순이익 / 매출액
    RatioDefinition(
        code="net_profit_margin",
        numerator=_Term("net_income", "flow_annual"),
        denominator=_Term("revenue", "flow_annual"),
    ),
    # 매출총이익 / 매출액
    RatioDefinition(
        code="gross_profit_margin",
        numerator=_Term("gross_profit", "flow_annual"),
        denominator=_Term("revenue", "flow_annual"),
    ),
    # 부채총계 / 자본총계 (금융업 not_applicable)
    RatioDefinition(
        code="debt_to_equity_ratio",
        numerator=_Term("total_liabilities", "instant_current"),
        denominator=_Term("total_equity", "instant_current"),
        financial_applicable=False,
    ),
    # 유동자산 / 유동부채 (금융업 not_applicable)
    RatioDefinition(
        code="current_ratio",
        numerator=_Term("current_assets", "instant_current"),
        denominator=_Term("current_liabilities", "instant_current"),
        financial_applicable=False,
    ),
    # 영업이익 / 이자비용 (금융업 not_applicable)
    RatioDefinition(
        code="interest_coverage_ratio",
        numerator=_Term("operating_profit", "flow_annual"),
        denominator=_Term("finance_costs", "flow_annual"),
        financial_applicable=False,
    ),
    # 매출액 / 평균자산 (Piotroski 자산회전율 개선 항목이 재사용)
    RatioDefinition(
        code="asset_turnover_ratio",
        numerator=_Term("revenue", "flow_annual"),
        denominator=_Term("total_assets", "instant_average"),
    ),
)

CATALOG_A_CODES: Final[tuple[str, ...]] = tuple(d.code for d in CATALOG_A)

# ---------------------------------------------------------------------------
# Catalog B (plan todo 12): growth, cash flow, valuation, Piotroski F-score.
# Same annual basis, purity, and missing-never-zero rules as catalog A.
# ---------------------------------------------------------------------------

# Additional stable reason codes used only by catalog B.
REASON_INCOMPATIBLE_DURATION: Final = "incompatible_duration"
REASON_MISSING_MARKET_DATA: Final = "missing_market_data"
REASON_INVALID_MARKET_CAP: Final = "invalid_market_cap"
REASON_NEGATIVE_FLOW_VALUE: Final = "negative_flow_value"

UNIT_SCORE: Final = "score"
UNIT_BOOLEAN: Final = "boolean"

# YoY/CAGR compare full-year periods only: a leap year shifts a fiscal-year
# duration by one day; anything more is a fiscal-month change (transition
# period) and makes the comparison invalid.
_DURATION_TOLERANCE_DAYS: Final = 3
# An N-year span is N*365 plus at most one leap day per 4 years; +-45 days
# tolerates fiscal-month shifts while keeping adjacent-year flows (gaps of
# ~365/730 days) far outside the window.
_CAGR_GAP_MARGIN_DAYS: Final = 45

_logger = logging.getLogger(__name__)


def _annual_flows(
    context: IndicatorContext, metric: CanonicalMetric
) -> tuple[MetricObservation, ...]:
    """All annual flow observations of one metric (quarter/ytd never used)."""
    return tuple(
        o for o in context.metrics if o.metric == metric and o.value_semantics == "annual"
    )


def _end_at_gap(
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


def _duration_days(observation: MetricObservation) -> int | None:
    if observation.period_start is None:
        return None
    return (observation.period_end - observation.period_start).days


def _durations_compatible(current: MetricObservation, prior: MetricObservation) -> bool:
    """Both periods full-year within tolerance; unknown duration fails closed."""
    current_days = _duration_days(current)
    prior_days = _duration_days(prior)
    if current_days is None or prior_days is None:
        # Cannot prove full-year comparability -> treat as incompatible.
        return False
    return abs(current_days - prior_days) <= _DURATION_TOLERANCE_DAYS


def _build_result(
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
    """Assemble an IndicatorResult with catalog-A provenance doctrine.

    ``evidence_ids`` default to the distinct receipt numbers of ``evidence``;
    Piotroski items pass pre-collected receipt ids instead. ``effective_date``
    defaults to the latest evidence period end, then the latest period end of
    ``metrics``, then the snapshot date (same fallback chain as catalog A).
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


# --- Growth ------------------------------------------------------------------


@dataclass(frozen=True)
class GrowthDefinition:
    """YoY growth of an annual flow: (current - prior) / prior.

    prior = the annual flow whose period end is 300-400 days before the
    current end (the same annual period one year earlier; quarter/half-year
    ends can never land in that window, and a fiscal-month change pushes the
    previous end outside it -> missing/missing_prior_period). Duration
    compatibility: both periods must be full-year durations within
    _DURATION_TOLERANCE_DAYS of each other - a short/long transition period
    (fiscal-month change) -> missing/incompatible_duration, never a naive
    comparison. prior == 0 -> missing/zero_denominator; prior < 0 ->
    invalid_input/negative_denominator (growth against a loss-making base
    flips the sign and is not meaningful - catalog A denominator doctrine).
    """

    code: str
    metric: CanonicalMetric
    version: str = FORMULA_SET_VERSION
    layer: IndicatorLayer = LAYER_STATEMENTS

    def compute(self, context: IndicatorContext) -> IndicatorResult:
        def result(
            value: Decimal | None,
            status: IndicatorStatus,
            reason_code: str | None,
            evidence: tuple[MetricObservation, ...] = (),
        ) -> IndicatorResult:
            return _build_result(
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

        flows = _annual_flows(context, self.metric)
        if not flows:
            return result(None, "missing", REASON_MISSING_METRIC)
        current, reason = _pick(flows, max(o.period_end for o in flows))
        if current is None:
            return result(None, "invalid_input", reason)
        prior_end = _end_at_gap(
            flows, current.period_end, _PRIOR_GAP_MIN_DAYS, _PRIOR_GAP_MAX_DAYS
        )
        if prior_end is None:
            return result(None, "missing", REASON_MISSING_PRIOR_PERIOD, (current,))
        prior, reason = _pick(flows, prior_end)
        if prior is None:
            return result(None, "invalid_input", reason, (current,))
        evidence = (prior, current)
        if not _durations_compatible(current, prior):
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
    _CAGR_GAP_MARGIN_DAYS; adjacent-year flows can never intrude). Same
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
    layer: IndicatorLayer = LAYER_STATEMENTS

    def compute(self, context: IndicatorContext) -> IndicatorResult:
        def result(
            value: Decimal | None,
            status: IndicatorStatus,
            reason_code: str | None,
            evidence: tuple[MetricObservation, ...] = (),
        ) -> IndicatorResult:
            return _build_result(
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

        flows = _annual_flows(context, self.metric)
        if not flows:
            return result(None, "missing", REASON_MISSING_METRIC)
        current, reason = _pick(flows, max(o.period_end for o in flows))
        if current is None:
            return result(None, "invalid_input", reason)
        base_end = _end_at_gap(
            flows,
            current.period_end,
            self.years * 365 - _CAGR_GAP_MARGIN_DAYS,
            self.years * 365 + _CAGR_GAP_MARGIN_DAYS,
        )
        if base_end is None:
            return result(None, "missing", REASON_MISSING_PRIOR_PERIOD, (current,))
        base, reason = _pick(flows, base_end)
        if base is None:
            return result(None, "invalid_input", reason, (current,))
        evidence = (base, current)
        if not _durations_compatible(current, base):
            return result(None, "missing", REASON_INCOMPATIBLE_DURATION, evidence)
        if base.value == 0:
            return result(None, "missing", REASON_ZERO_DENOMINATOR, evidence)
        if base.value < 0:
            return result(None, "invalid_input", REASON_NEGATIVE_DENOMINATOR, evidence)
        if current.value < 0:
            return result(None, "invalid_input", REASON_NEGATIVE_FLOW_VALUE, evidence)
        ratio = current.value / base.value
        return result(ratio ** (Decimal(1) / self.years) - 1, "ok", None, evidence)


# --- Cash flow ---------------------------------------------------------------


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
    layer: IndicatorLayer = LAYER_STATEMENTS

    def compute(self, context: IndicatorContext) -> IndicatorResult:
        def result(
            value: Decimal | None,
            status: IndicatorStatus,
            reason_code: str | None,
            evidence: tuple[MetricObservation, ...] = (),
            unit: str = "",
        ) -> IndicatorResult:
            return _build_result(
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

        flows = _annual_flows(context, self.metric)
        if not flows:
            return result(None, "missing", REASON_MISSING_METRIC)
        current, reason = _pick(flows, max(o.period_end for o in flows))
        if current is None:
            return result(None, "invalid_input", reason)
        return result(current.value, "ok", None, (current,), current.currency)


@dataclass(frozen=True)
class FcfDefinition:
    """Free cash flow = operating cash flow - PP&E acquisition outflow, latest annual period.

    purchase_of_property_plant_and_equipment sign rule: DART cash-flow
    statements record 유형자산의 취득 (PP&E
    acquisition) as a NEGATIVE investing outflow, so the outflow is abs(raw)
    and either raw sign yields the same FCF. The raw sign is verified with a
    log: every computation logs the raw value at DEBUG, and a POSITIVE raw
    value (convention broken, or a disposal row) is logged at INFO for
    operator review - abs() is still applied, never a silent guess. The
    PP&E acquisition must share operating CF's period end (they are one CF
    statement).
    financial sector -> not_applicable: capex is not meaningful for
    banks/insurers and v1 deliberately defines no arbitrary FCF for them.
    """

    code: str
    version: str = FORMULA_SET_VERSION
    layer: IndicatorLayer = LAYER_STATEMENTS

    def compute(self, context: IndicatorContext) -> IndicatorResult:
        def result(
            value: Decimal | None,
            status: IndicatorStatus,
            reason_code: str | None,
            evidence: tuple[MetricObservation, ...] = (),
            unit: str = "",
        ) -> IndicatorResult:
            return _build_result(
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
        cfo_flows = _annual_flows(context, "operating_cash_flow")
        if not cfo_flows:
            return result(None, "missing", REASON_MISSING_METRIC)
        current_end = max(o.period_end for o in cfo_flows)
        cfo, reason = _pick(cfo_flows, current_end)
        if cfo is None:
            return result(None, "invalid_input", reason)
        capex, reason = _pick(
            _annual_flows(context, "purchase_of_property_plant_and_equipment"), current_end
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


# --- Valuation (current point-in-time only) -----------------------------------


@dataclass(frozen=True)
class ValuationDefinition:
    """Latest market cap / latest annual denominator - CURRENT point-in-time only.

    Numerator: the latest market_observation marcap (points without a marcap,
    e.g. OHLCV-only rows, are skipped; close x shares back-computation is
    forbidden by plan todo 9). Historical valuation is never computed: no
    marcap history is guaranteed, so the numerator is always the LATEST marcap
    observation. Two different marcaps on one trade date ->
    invalid_input/conflicting_values; marcap <= 0 ->
    invalid_input/invalid_market_cap (a listed company's market cap cannot be
    non-positive; that row is malformed).
    Denominator policy per plan todo 12 (DELIBERATELY different from catalog
    A): denominator == 0 OR < 0 -> status "missing" (zero/negative_denominator).
    Negative earnings or equity are legitimate economic states that make the
    multiple meaningless; they are not malformed input. Flow denominators use
    the latest ANNUAL flow; equity uses the latest instant balance (a balance
    is a balance at any fiscal date - catalog A instant doctrine).
    effective_date is the marcap trade date: that is what the value describes.
    """

    code: str
    denominator: _Term
    version: str = FORMULA_SET_VERSION
    layer: IndicatorLayer = LAYER_MARKET

    def compute(self, context: IndicatorContext) -> IndicatorResult:
        def result(
            value: Decimal | None,
            status: IndicatorStatus,
            reason_code: str | None,
            evidence: tuple[MetricObservation, ...] = (),
            effective_date: date | None = None,
        ) -> IndicatorResult:
            return _build_result(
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
        denominator = _eval_term(context, self.denominator)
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


# --- Piotroski F-score --------------------------------------------------------
#
# Two consecutive annual periods, 8 binary items (score 0-8). v1 deviations
# from Piotroski's classic 9-item score, both deliberate:
# - Leverage item proxy: the classic definition is long-term debt / total
#   assets DECLINING. v1 has no long-term-debt canonical metric, so the proxy
#   is total_liabilities/total_equity (= catalog A debt_to_equity_ratio)
#   declining. This proxy
#   must also be documented in README.md (plan todos 12/18).
# - Share-issuance item EXCLUDED: no shares-outstanding history exists (the
#   market-data probe confirmed KRX-MARCAP listed-shares series start only at
#   collection time - plan Findings), so the item could never be evaluated
#   honestly. The score is therefore 0-8, not 0-9.
# All-or-nothing: if any item is not ok, piotroski_f_score takes the FIRST
# failing item's status/reason in the fixed item order below (comparison year
# missing -> missing/missing_prior_period). Partial scores are never emitted.
# financial sector: debt_to_equity_ratio/current_ratio are not_applicable
# (catalog A),
# so items 5/6 and the aggregate are not_applicable as well - the classic
# score was never designed for banks/insurers.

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


def _term_component(term: _TermValue) -> _Component:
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
    """Binary item comparing a catalog-A ratio between the two annual periods."""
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
    prior_end = _end_at_gap(context.metrics, current_end, _PRIOR_GAP_MIN_DAYS, _PRIOR_GAP_MAX_DAYS)
    prior_ctx = (
        replace(context, metrics=tuple(o for o in context.metrics if o.period_end <= prior_end))
        if prior_end is not None
        else None
    )
    by_code = {d.code: d for d in CATALOG_A}
    cfo = _term_component(_eval_term(current_ctx, _Term("operating_cash_flow", "flow_annual")))
    net_income = _term_component(_eval_term(current_ctx, _Term("net_income", "flow_annual")))
    items = (
        _binary(_component_of(by_code["return_on_assets"].compute(current_ctx)), lambda v: v > 0),
        _binary(cfo, lambda v: v > 0),
        _pair_item(current_ctx, prior_ctx, by_code["return_on_assets"], improve=True),
        _cfo_above_net_income(cfo, net_income),
        _pair_item(current_ctx, prior_ctx, by_code["debt_to_equity_ratio"], improve=False),
        _pair_item(current_ctx, prior_ctx, by_code["current_ratio"], improve=True),
        _pair_item(current_ctx, prior_ctx, by_code["gross_profit_margin"], improve=True),
        _pair_item(current_ctx, prior_ctx, by_code["asset_turnover_ratio"], improve=True),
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
    layer: IndicatorLayer = LAYER_STATEMENTS

    def compute(self, context: IndicatorContext) -> IndicatorResult:
        inputs = _fscore_inputs(context)
        item = inputs.items[self.item_index]
        return _build_result(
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
    layer: IndicatorLayer = LAYER_STATEMENTS

    def compute(self, context: IndicatorContext) -> IndicatorResult:
        inputs = _fscore_inputs(context)
        evidence_ids = tuple(sorted({ref for item in inputs.items for ref in item.evidence_ids}))
        for item in inputs.items:
            if item.status != "ok":
                return _build_result(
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
        return _build_result(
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


# Catalog B (plan todo 12). All annual basis; same formula set version as A.
CATALOG_B: Final[tuple[IndicatorDefinition, ...]] = (
    # 성장: 전년 동기(annual) 대비 증가율 + 매출 3년 CAGR
    GrowthDefinition(code="revenue_year_over_year_growth", metric="revenue"),
    GrowthDefinition(code="operating_profit_year_over_year_growth", metric="operating_profit"),
    GrowthDefinition(code="net_income_year_over_year_growth", metric="net_income"),
    CagrDefinition(code="revenue_compound_annual_growth_rate_3year", metric="revenue", years=3),
    # 현금: 영업CF 수준, FCF, 영업CF/당기순이익
    CashLevelDefinition(code="operating_cash_flow", metric="operating_cash_flow"),
    FcfDefinition(code="free_cash_flow"),
    RatioDefinition(
        code="operating_cash_flow_to_net_income",
        numerator=_Term("operating_cash_flow", "flow_annual"),
        denominator=_Term("net_income", "flow_annual"),
    ),
    # 가치(현재 시점만): 최신 시총 / 최근 annual (순이익|자본|매출|영업CF)
    ValuationDefinition(
        code="price_to_earnings_ratio", denominator=_Term("net_income", "flow_annual")
    ),
    ValuationDefinition(
        code="price_to_book_ratio", denominator=_Term("total_equity", "instant_current")
    ),
    ValuationDefinition(
        code="price_to_sales_ratio", denominator=_Term("revenue", "flow_annual")
    ),
    ValuationDefinition(
        code="price_to_cash_flow_ratio",
        denominator=_Term("operating_cash_flow", "flow_annual"),
    ),
    # Piotroski 8개 항목(항목별 근거 보존) + 종합 점수
    *(
        PiotroskiItemDefinition(code=code, item_index=index)
        for index, code in enumerate(F_SCORE_ITEM_CODES)
    ),
    PiotroskiScoreDefinition(code="piotroski_f_score"),
)

CATALOG_B_CODES: Final[tuple[str, ...]] = tuple(d.code for d in CATALOG_B)
