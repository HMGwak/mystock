"""Shared fixture builders for growth, cash-flow, valuation and Piotroski tests.

These formulas are exercised from three test files (the growth + cash_flow
sections of test_formula_statements.py, test_formula_valuation.py, and
test_formula_piotroski.py). All three need the same observation/context
builders and date/receipt constants, so they live here once rather than
duplicated per file. Not itself a test module (no test_ prefix).

The ``_b`` suffix on the imported aliases in those files is a leftover of the
old CATALOG_A/CATALOG_B split; it only disambiguates against the ratio-shaped
builders defined locally in test_formula_statements.py.
"""

from datetime import date, datetime
from decimal import Decimal

from mystock.compute.account_mapping import CanonicalMetric
from mystock.compute.catalog import CATALOG_B
from mystock.compute.context import (
    IndicatorContext,
    IndicatorDefinition,
    MetricObservation,
    SnapshotSpec,
    Subject,
)
from mystock.domain import CorporationId, MarketPoint, SecurityId, ValueSemantics

DEFS: dict[str, IndicatorDefinition] = {d.code: d for d in CATALOG_B}

END_2021 = date(2021, 12, 31)
END_2022 = date(2022, 12, 31)
END_2023 = date(2023, 12, 31)
END_2024 = date(2024, 12, 31)
START_2021 = date(2021, 1, 1)
START_2022 = date(2022, 1, 1)
START_2023 = date(2023, 1, 1)
START_2024 = date(2024, 1, 1)
TRADE_DATE = date(2025, 6, 30)
SNAPSHOT = SnapshotSpec(available_as_of=datetime(2025, 7, 1), ingested_through=datetime(2025, 7, 1))

RECEIPT_2024 = "20250301000001"  # FY2024 annual filing
RECEIPT_2023 = "20240301000001"  # FY2023 annual filing
RECEIPT_2022 = "20230301000001"  # FY2022 annual filing

# DART standard id for 유형자산의 취득 (PP&E acquisition, investing outflow).
CAPEX_STD_ID = "ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"


def obs(
    metric: CanonicalMetric,
    value: str,
    period_end: date,
    *,
    semantics: ValueSemantics = "instant",
    role: str = "current",
    receipt_no: str = RECEIPT_2024,
) -> MetricObservation:
    return MetricObservation(
        metric=metric,
        value=Decimal(value),
        value_semantics=semantics,
        period_role=role,
        period_start=None,
        period_end=period_end,
        currency="KRW",
        receipt_no=receipt_no,
    )


def flow(
    metric: CanonicalMetric,
    value: str,
    period_end: date,
    *,
    start: date,
    role: str = "current",
    receipt_no: str = RECEIPT_2024,
) -> MetricObservation:
    return MetricObservation(
        metric=metric,
        value=Decimal(value),
        value_semantics="annual",
        period_role=role,
        period_start=start,
        period_end=period_end,
        currency="KRW",
        receipt_no=receipt_no,
    )


def mkt(market_cap: str | None, trade_date: date = TRADE_DATE) -> MarketPoint:
    return MarketPoint(
        security_id=SecurityId(10),
        trade_date=trade_date,
        close=Decimal("100"),
        market_cap=Decimal(market_cap) if market_cap is not None else None,
        listed_shares=None,
    )


def ctx(
    *metrics: MetricObservation,
    industry_code: str | None = "26",
    market: tuple[MarketPoint, ...] = (),
) -> IndicatorContext:
    # KSIC 26 = electronic components manufacturing (non-financial).
    return IndicatorContext(
        subject=Subject(CorporationId(1), SecurityId(10)),
        industry_code=industry_code,
        fiscal_month=12,
        snapshot=SNAPSHOT,
        metrics=metrics,
        market=market,
    )
