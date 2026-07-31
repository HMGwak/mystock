"""Indicator-side contract types (design-advisory section 6).

Owned by the indicators layer: the compute engine (todo 13) builds an
IndicatorContext from snapshot-selected Layer 1 facts, formula definitions
(the per-indicator modules under l2a/ — and later l2b/ for second-order —
assembled in catalog.py)
consume it as pure functions, and the
Layer 2 writer persists IndicatorResult rows. No DB, network, or clock
access anywhere in this module.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Protocol

from mystock.compute.account_mapping import AccountResolution, CanonicalMetric
from mystock.domain.facts import MarketPoint
from mystock.domain.identifiers import (
    CorporationId,
    IndicatorStatus,
    SecurityId,
    StatementScope,
    ValueSemantics,
)


@dataclass(frozen=True)
class Subject:
    """Who an indicator value is about (a corporation, optionally a security)."""

    corporation_id: CorporationId
    security_id: SecurityId | None = None


@dataclass(frozen=True)
class SnapshotSpec:
    """Point-in-time selection policy the engine applies to build a context.

    Formulas never read this directly for values; it is carried so results can
    be traced back to the exact snapshot policy that produced the inputs.
    """

    available_as_of: datetime
    ingested_through: datetime
    scope_order: tuple[StatementScope, ...] = ("CFS", "OFS")
    restatement_policy: Literal["latest_available"] = "latest_available"


@dataclass(frozen=True)
class MetricObservation:
    """One canonical metric value resolved from Layer 1 facts.

    ``period_role`` (current/comparative column label) is provenance only:
    formula selection is driven by ``value_semantics`` + ``period_end``, so a
    mislabeled role can never silently promote a comparative row. The compute
    engine is expected to snapshot-select one filing per period upstream; two
    observations claiming different values for the same metric and period end
    are malformed input, not a choice to be made here.
    """

    metric: CanonicalMetric
    value: Decimal
    value_semantics: ValueSemantics
    period_role: str
    period_start: date | None
    period_end: date
    currency: str
    receipt_no: str  # filing rcept_no: revision token + provenance


def metric_observations(
    resolutions: Iterable[AccountResolution],
) -> tuple[MetricObservation, ...]:
    """Project AccountResolver output into MetricObservations.

    Unresolved facts are skipped here; the resolver already reported each one
    with an explicit reason_code. Pure - usable by the engine and tests.
    """

    observations: list[MetricObservation] = []
    for resolution in resolutions:
        if resolution.status != "resolved" or resolution.metric is None:
            continue
        fact = resolution.fact
        observations.append(
            MetricObservation(
                metric=resolution.metric,
                value=fact.amount,
                value_semantics=fact.value_semantics,
                period_role=fact.period_role,
                period_start=fact.period_start,
                period_end=fact.period_end,
                currency=fact.currency,
                receipt_no=fact.receipt_no,
            )
        )
    return tuple(observations)


@dataclass(frozen=True)
class IndicatorContext:
    """Everything a pure formula is allowed to see for one company."""

    subject: Subject
    industry_code: str | None  # KSIC; divisions 64-66 classify as financial
    fiscal_month: int | None
    snapshot: SnapshotSpec
    metrics: tuple[MetricObservation, ...]
    market: tuple[MarketPoint, ...] = ()


@dataclass(frozen=True)
class IndicatorResult:
    """One computed indicator value (or an explicit non-ok status).

    ``value`` is set iff status == "ok"; missing data is never coerced to
    zero. ``evidence_ids`` are the receipt numbers of the input facts (Layer 1
    provenance; the engine can join them to l1b_account_value ids at write time).
    """

    subject: Subject
    code: str
    formula_version: str
    effective_date: date
    basis: str  # catalog A is always "annual"
    value: Decimal | None
    unit: str
    status: IndicatorStatus
    reason_code: str | None
    evidence_ids: tuple[str, ...]


class IndicatorDefinition(Protocol):
    """Contract every formula implements (design-advisory section 6)."""

    @property
    def code(self) -> str: ...

    @property
    def version(self) -> str: ...

    def compute(self, context: IndicatorContext) -> IndicatorResult: ...


def compute_company_indicators(
    context: IndicatorContext,
    definitions: Iterable[IndicatorDefinition],
) -> tuple[IndicatorResult, ...]:
    """Pure: apply every definition to one company's context, in order.

    Unexpected exceptions propagate: only recognized absence or
    inapplicability may become a non-ok IndicatorResult (the engine treats an
    exception as a failed run, never as a missing value).
    """

    return tuple(definition.compute(context) for definition in definitions)
