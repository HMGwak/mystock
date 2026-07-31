"""Formula catalog B tests: growth, cash flow, valuation, Piotroski F-score.

All cases are annual basis. Expected values are hand-calculated Decimals;
repeating results (CAGR fractional powers) are asserted against the identical
Decimal expression, which is deterministic under the default decimal context
(precision 28), plus an explicit hand-computed approximation bound.
"""

import logging
from datetime import date, datetime
from decimal import Decimal

import pytest

from mystock.compute.account_mapping import AccountResolver, CanonicalMetric
from mystock.compute.catalog import (
    CATALOG_B,
    CATALOG_B_CODES,
    F_SCORE_ITEM_CODES,
)
from mystock.compute.context import (
    IndicatorContext,
    IndicatorDefinition,
    MetricObservation,
    SnapshotSpec,
    Subject,
    compute_company_indicators,
    metric_observations,
)
from mystock.compute.terms import (
    BASIS_ANNUAL,
    FORMULA_SET_VERSION,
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
)
from mystock.domain import (
    CorporationId,
    FinancialFact,
    MarketPoint,
    SecurityId,
    ValueSemantics,
)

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


# --- revenue_yoy / operating_income_yoy / net_income_yoy ------------------------


def test_revenue_yoy_hand_calculated() -> None:
    context = ctx(
        flow("revenue", "1200", END_2024, start=START_2024),
        flow("revenue", "1000", END_2023, start=START_2023, role="comparative"),
    )
    result = DEFS["revenue_year_over_year_growth"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("0.2")  # (1200 - 1000) / 1000
    assert result.effective_date == END_2024
    assert result.basis == BASIS_ANNUAL
    assert result.unit == UNIT_RATIO
    # Both flows came from the same filing (당기 + 전기 columns).
    assert result.evidence_ids == (RECEIPT_2024,)


def test_operating_income_yoy_hand_calculated() -> None:
    context = ctx(
        flow("operating_profit", "150", END_2024, start=START_2024),
        flow("operating_profit", "100", END_2023, start=START_2023, role="comparative"),
    )
    result = DEFS["operating_profit_year_over_year_growth"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("0.5")


def test_net_income_yoy_negative_current_is_ok() -> None:
    context = ctx(
        flow("net_income", "-50", END_2024, start=START_2024),
        flow("net_income", "100", END_2023, start=START_2023, role="comparative"),
    )
    result = DEFS["net_income_year_over_year_growth"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("-1.5")  # (-50 - 100) / 100


def test_yoy_missing_metric() -> None:
    context = ctx(flow("operating_profit", "150", END_2024, start=START_2024))
    result = DEFS["revenue_year_over_year_growth"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_METRIC
    assert result.value is None


def test_yoy_quarterly_flow_never_used() -> None:
    context = ctx(
        obs("revenue", "900", END_2024, semantics="quarter"),
        flow("revenue", "1000", END_2023, start=START_2023),
    )
    result = DEFS["revenue_year_over_year_growth"].compute(context)
    # Only one ANNUAL flow exists; the quarter can never substitute (no TTM).
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_PRIOR_PERIOD


def test_yoy_prior_year_missing() -> None:
    context = ctx(flow("revenue", "1200", END_2024, start=START_2024))
    result = DEFS["revenue_year_over_year_growth"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_PRIOR_PERIOD


def test_yoy_fiscal_month_change_period_end_outside_window() -> None:
    # Fiscal-month change: the previous fiscal year ends 2024-03-31, only 275
    # days before the current end - not the same annual period a year earlier.
    context = ctx(
        flow("revenue", "1200", END_2024, start=START_2024),
        flow("revenue", "1000", date(2024, 3, 31), start=date(2023, 4, 1), role="comparative"),
    )
    result = DEFS["revenue_year_over_year_growth"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_PRIOR_PERIOD


def test_yoy_fiscal_month_change_transition_period_incompatible() -> None:
    # Sharper case: period ends ARE ~1 year apart, but the prior "annual"
    # period is a 9-month transition period (2023-04-01..2023-12-31) after a
    # fiscal-month change - durations are incompatible, never compare naively.
    context = ctx(
        flow("revenue", "1200", END_2024, start=START_2024),
        flow("revenue", "900", END_2023, start=date(2023, 4, 1), role="comparative"),
    )
    assert (END_2024 - END_2023).days == 366  # gap window passes
    assert (END_2023 - date(2023, 4, 1)).days == 274  # but duration is 9 months
    result = DEFS["revenue_year_over_year_growth"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_INCOMPATIBLE_DURATION


def test_yoy_missing_period_start_is_incompatible() -> None:
    unknown_duration = MetricObservation(
        metric="revenue",
        value=Decimal("1000"),
        value_semantics="annual",
        period_role="comparative",
        period_start=None,  # unknown duration cannot be proven comparable
        period_end=END_2023,
        currency="KRW",
        receipt_no=RECEIPT_2024,
    )
    context = ctx(flow("revenue", "1200", END_2024, start=START_2024), unknown_duration)
    result = DEFS["revenue_year_over_year_growth"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_INCOMPATIBLE_DURATION


def test_yoy_prior_zero_is_missing() -> None:
    context = ctx(
        flow("revenue", "1200", END_2024, start=START_2024),
        flow("revenue", "0", END_2023, start=START_2023, role="comparative"),
    )
    result = DEFS["revenue_year_over_year_growth"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_ZERO_DENOMINATOR


def test_yoy_prior_negative_is_invalid_input() -> None:
    # A loss-making base flips the sign of the growth rate - not meaningful.
    context = ctx(
        flow("operating_profit", "50", END_2024, start=START_2024),
        flow("operating_profit", "-100", END_2023, start=START_2023, role="comparative"),
    )
    result = DEFS["operating_profit_year_over_year_growth"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_NEGATIVE_DENOMINATOR


def test_yoy_uses_latest_two_years_when_three_present() -> None:
    context = ctx(
        flow("revenue", "1200", END_2024, start=START_2024),
        flow("revenue", "1000", END_2023, start=START_2023, role="comparative"),
        flow("revenue", "800", END_2022, start=START_2022, receipt_no=RECEIPT_2023),
    )
    result = DEFS["revenue_year_over_year_growth"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("0.2")  # 2023 vs 2024, never 2022
    assert result.effective_date == END_2024


def test_yoy_conflicting_current_values_is_invalid_input() -> None:
    # Adversarial: a restated duplicate leaking through snapshot selection.
    context = ctx(
        flow("revenue", "1200", END_2024, start=START_2024),
        flow("revenue", "999", END_2024, start=START_2024, receipt_no=RECEIPT_2023),
        flow("revenue", "1000", END_2023, start=START_2023, role="comparative"),
    )
    result = DEFS["revenue_year_over_year_growth"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_CONFLICTING_VALUES


# --- revenue_cagr_3y ------------------------------------------------------------


def test_revenue_cagr_3y_hand_calculated() -> None:
    context = ctx(
        flow("revenue", "1331", END_2024, start=START_2024),
        flow("revenue", "1100", END_2023, start=START_2023, role="comparative"),
        flow("revenue", "1000", END_2021, start=START_2021, receipt_no=RECEIPT_2022),
    )
    result = DEFS["revenue_compound_annual_growth_rate_3year"].compute(context)
    # Hand check: (1331/1000) ** (1/3) - 1 == 1.1 - 1 == 0.1 (1.331 == 1.1**3).
    expected = (Decimal("1331") / Decimal("1000")) ** (Decimal(1) / 3) - 1
    assert result.status == "ok"
    assert result.value == expected
    assert abs(result.value - Decimal("0.1")) < Decimal("1e-18")
    assert result.effective_date == END_2024
    assert result.evidence_ids == (RECEIPT_2022, RECEIPT_2024)


def test_revenue_cagr_3y_decline() -> None:
    context = ctx(
        flow("revenue", "512", END_2024, start=START_2024),
        flow("revenue", "1000", END_2021, start=START_2021, receipt_no=RECEIPT_2022),
    )
    result = DEFS["revenue_compound_annual_growth_rate_3year"].compute(context)
    # Hand check: (512/1000) ** (1/3) - 1 == 0.8 - 1 == -0.2.
    expected = (Decimal("512") / Decimal("1000")) ** (Decimal(1) / 3) - 1
    assert result.status == "ok"
    assert result.value == expected
    assert abs(result.value - Decimal("-0.2")) < Decimal("1e-18")


def test_revenue_cagr_3y_current_zero_is_minus_one() -> None:
    context = ctx(
        flow("revenue", "0", END_2024, start=START_2024),
        flow("revenue", "1000", END_2021, start=START_2021, receipt_no=RECEIPT_2022),
    )
    result = DEFS["revenue_compound_annual_growth_rate_3year"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("-1")


def test_revenue_cagr_3y_base_missing() -> None:
    context = ctx(
        flow("revenue", "1331", END_2024, start=START_2024),
        flow("revenue", "1100", END_2023, start=START_2023, role="comparative"),
    )
    result = DEFS["revenue_compound_annual_growth_rate_3year"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_PRIOR_PERIOD


def test_revenue_cagr_3y_base_zero_is_missing() -> None:
    context = ctx(
        flow("revenue", "100", END_2024, start=START_2024),
        flow("revenue", "0", END_2021, start=START_2021, receipt_no=RECEIPT_2022),
    )
    result = DEFS["revenue_compound_annual_growth_rate_3year"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_ZERO_DENOMINATOR


def test_revenue_cagr_3y_base_negative_is_invalid_input() -> None:
    context = ctx(
        flow("revenue", "100", END_2024, start=START_2024),
        flow("revenue", "-1000", END_2021, start=START_2021, receipt_no=RECEIPT_2022),
    )
    result = DEFS["revenue_compound_annual_growth_rate_3year"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_NEGATIVE_DENOMINATOR


def test_revenue_cagr_3y_current_negative_is_invalid_input() -> None:
    # Negative revenue is malformed AND would make the fractional power
    # undefined - it must never reach Decimal.__pow__ (InvalidOperation).
    context = ctx(
        flow("revenue", "-100", END_2024, start=START_2024),
        flow("revenue", "1000", END_2021, start=START_2021, receipt_no=RECEIPT_2022),
    )
    result = DEFS["revenue_compound_annual_growth_rate_3year"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_NEGATIVE_FLOW_VALUE


def test_revenue_cagr_3y_incompatible_durations() -> None:
    context = ctx(
        flow("revenue", "1331", END_2024, start=START_2024),
        flow("revenue", "1000", END_2021, start=date(2021, 7, 1), receipt_no=RECEIPT_2022),
    )
    result = DEFS["revenue_compound_annual_growth_rate_3year"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_INCOMPATIBLE_DURATION


# --- operating_cf / fcf / cf_to_net_income ---------------------------------------


def test_operating_cf_passthrough() -> None:
    context = ctx(flow("operating_cash_flow", "250", END_2024, start=START_2024))
    result = DEFS["operating_cash_flow"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("250")
    assert result.unit == "KRW"  # statement currency, not a ratio
    assert result.effective_date == END_2024


def test_operating_cf_negative_is_ok() -> None:
    context = ctx(flow("operating_cash_flow", "-30", END_2024, start=START_2024))
    result = DEFS["operating_cash_flow"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("-30")


def test_operating_cf_missing() -> None:
    context = ctx(flow("revenue", "100", END_2024, start=START_2024))
    result = DEFS["operating_cash_flow"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_METRIC
    assert result.unit == ""  # no observation -> no currency to report


def test_fcf_hand_calculated_negative_capex() -> None:
    # DART convention: 유형자산의 취득 is stored as a NEGATIVE outflow.
    context = ctx(
        flow("operating_cash_flow", "250", END_2024, start=START_2024),
        flow("purchase_of_property_plant_and_equipment", "-80", END_2024, start=START_2024),
    )
    result = DEFS["free_cash_flow"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("170")  # 250 - abs(-80)
    assert result.unit == "KRW"
    assert result.evidence_ids == (RECEIPT_2024,)


def test_fcf_positive_capex_sign_variant_same_result_and_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Adversarial sign variant: a POSITIVE raw capex breaks the convention.
    # abs() must yield the identical FCF, and the anomaly must hit the log.
    context = ctx(
        flow("operating_cash_flow", "250", END_2024, start=START_2024),
        flow("purchase_of_property_plant_and_equipment", "80", END_2024, start=START_2024),
    )
    with caplog.at_level(
        logging.INFO, logger="mystock.compute.l2a.formula.statements.cash_flow.free_cash_flow"
    ):
        result = DEFS["free_cash_flow"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("170")
    assert any(
        "raw value positive" in record.message for record in caplog.records
    )


def test_fcf_zero_capex() -> None:
    context = ctx(
        flow("operating_cash_flow", "250", END_2024, start=START_2024),
        flow("purchase_of_property_plant_and_equipment", "0", END_2024, start=START_2024),
    )
    result = DEFS["free_cash_flow"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("250")


def test_fcf_missing_capex() -> None:
    context = ctx(flow("operating_cash_flow", "250", END_2024, start=START_2024))
    result = DEFS["free_cash_flow"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_METRIC


def test_fcf_capex_other_period_not_used() -> None:
    # capex exists only for the PRIOR year - it must not pair with current CF.
    context = ctx(
        flow("operating_cash_flow", "250", END_2024, start=START_2024),
        flow(
            "purchase_of_property_plant_and_equipment",
            "-80",
            END_2023,
            start=START_2023,
            role="comparative",
        ),
    )
    result = DEFS["free_cash_flow"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_METRIC


def test_fcf_conflicting_capex_is_invalid_input() -> None:
    context = ctx(
        flow("operating_cash_flow", "250", END_2024, start=START_2024),
        flow("purchase_of_property_plant_and_equipment", "-80", END_2024, start=START_2024),
        flow(
            "purchase_of_property_plant_and_equipment",
            "-85",
            END_2024,
            start=START_2024,
            receipt_no=RECEIPT_2023,
        ),
    )
    result = DEFS["free_cash_flow"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_CONFLICTING_VALUES


def test_fcf_financial_sector_not_applicable() -> None:
    # No arbitrary FCF definition for banks/insurers (plan todo 12).
    context = ctx(
        flow("operating_cash_flow", "250", END_2024, start=START_2024),
        flow("purchase_of_property_plant_and_equipment", "-80", END_2024, start=START_2024),
        industry_code="641",
    )
    result = DEFS["free_cash_flow"].compute(context)
    assert result.status == "not_applicable"
    assert result.reason_code == REASON_NOT_APPLICABLE_SECTOR
    assert result.value is None


def test_cf_to_net_income_hand_calculated() -> None:
    context = ctx(
        flow("operating_cash_flow", "250", END_2024, start=START_2024),
        flow("net_income", "100", END_2024, start=START_2024),
    )
    result = DEFS["operating_cash_flow_to_net_income"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("2.5")
    assert result.unit == UNIT_RATIO


def test_cf_to_net_income_zero_denominator() -> None:
    context = ctx(
        flow("operating_cash_flow", "250", END_2024, start=START_2024),
        flow("net_income", "0", END_2024, start=START_2024),
    )
    result = DEFS["operating_cash_flow_to_net_income"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_ZERO_DENOMINATOR


def test_cf_to_net_income_negative_denominator() -> None:
    context = ctx(
        flow("operating_cash_flow", "250", END_2024, start=START_2024),
        flow("net_income", "-100", END_2024, start=START_2024),
    )
    result = DEFS["operating_cash_flow_to_net_income"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_NEGATIVE_DENOMINATOR


# --- per / pbr / psr / pcr (current point-in-time only) ---------------------------


def test_per_hand_calculated() -> None:
    context = ctx(
        flow("net_income", "250", END_2024, start=START_2024),
        market=(mkt("5000"),),
    )
    result = DEFS["price_to_earnings_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("20")  # 5000 / 250
    assert result.effective_date == TRADE_DATE  # the marcap date is what PER describes
    assert result.evidence_ids == (RECEIPT_2024,)


def test_pbr_hand_calculated() -> None:
    context = ctx(obs("total_equity", "2500", END_2024), market=(mkt("5000"),))
    result = DEFS["price_to_book_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("2")


def test_psr_hand_calculated() -> None:
    context = ctx(
        flow("revenue", "10000", END_2024, start=START_2024),
        market=(mkt("5000"),),
    )
    result = DEFS["price_to_sales_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("0.5")


def test_pcr_hand_calculated() -> None:
    context = ctx(
        flow("operating_cash_flow", "500", END_2024, start=START_2024),
        market=(mkt("5000"),),
    )
    result = DEFS["price_to_cash_flow_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("10")


def test_per_negative_earnings_is_missing() -> None:
    # Acceptance case: a negative-earnings PER is meaningless -> missing (never
    # a negative multiple, never invalid_input - a legitimate economic state).
    context = ctx(
        flow("net_income", "-250", END_2024, start=START_2024),
        market=(mkt("5000"),),
    )
    result = DEFS["price_to_earnings_ratio"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_NEGATIVE_DENOMINATOR
    assert result.value is None


def test_per_zero_earnings_is_missing() -> None:
    context = ctx(
        flow("net_income", "0", END_2024, start=START_2024),
        market=(mkt("5000"),),
    )
    result = DEFS["price_to_earnings_ratio"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_ZERO_DENOMINATOR


def test_pbr_negative_equity_is_missing() -> None:
    # Adversarial: capital impairment -> PBR meaningless -> missing.
    context = ctx(obs("total_equity", "-2500", END_2024), market=(mkt("5000"),))
    result = DEFS["price_to_book_ratio"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_NEGATIVE_DENOMINATOR


def test_pcr_negative_operating_cf_is_missing() -> None:
    context = ctx(
        flow("operating_cash_flow", "-500", END_2024, start=START_2024),
        market=(mkt("5000"),),
    )
    result = DEFS["price_to_cash_flow_ratio"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_NEGATIVE_DENOMINATOR


def test_valuation_missing_market_data() -> None:
    context = ctx(flow("net_income", "250", END_2024, start=START_2024))
    for code in (
        "price_to_earnings_ratio",
        "price_to_book_ratio",
        "price_to_sales_ratio",
        "price_to_cash_flow_ratio",
    ):
        result = DEFS[code].compute(context)
        assert result.status == "missing"
        assert result.reason_code == REASON_MISSING_MARKET_DATA


def test_valuation_ohlcv_only_point_is_missing_market_data() -> None:
    # OHLCV rows carry no marcap; close x shares back-computation is forbidden.
    context = ctx(
        flow("net_income", "250", END_2024, start=START_2024),
        market=(mkt(None),),
    )
    result = DEFS["price_to_earnings_ratio"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_MARKET_DATA


def test_valuation_uses_latest_marcap_point() -> None:
    context = ctx(
        flow("net_income", "250", END_2024, start=START_2024),
        market=(mkt("4000", date(2025, 5, 31)), mkt("5000", TRADE_DATE)),
    )
    result = DEFS["price_to_earnings_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("20")
    assert result.effective_date == TRADE_DATE


def test_valuation_skips_ohlcv_point_for_older_marcap() -> None:
    context = ctx(
        flow("net_income", "250", END_2024, start=START_2024),
        market=(mkt("5000", date(2025, 5, 31)), mkt(None, TRADE_DATE)),
    )
    result = DEFS["price_to_earnings_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("20")
    assert result.effective_date == date(2025, 5, 31)


def test_valuation_conflicting_marcap_same_date_is_invalid_input() -> None:
    context = ctx(
        flow("net_income", "250", END_2024, start=START_2024),
        market=(mkt("5000"), mkt("5001")),
    )
    result = DEFS["price_to_earnings_ratio"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_CONFLICTING_VALUES


def test_valuation_nonpositive_marcap_is_invalid_input() -> None:
    for market_cap in ("0", "-5000"):
        context = ctx(
            flow("net_income", "250", END_2024, start=START_2024),
            market=(mkt(market_cap),),
        )
        result = DEFS["price_to_earnings_ratio"].compute(context)
        assert result.status == "invalid_input"
        assert result.reason_code == REASON_INVALID_MARKET_CAP


def test_valuation_missing_denominator_metric() -> None:
    context = ctx(market=(mkt("5000"),))
    result = DEFS["price_to_earnings_ratio"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_METRIC


# --- Piotroski F-score (8 items, two consecutive annual periods) -------------------


def fscore_metrics(cfo_2024: str = "250") -> tuple[MetricObservation, ...]:
    """Two-year fixture, hand-calibrated so every item scores 1 (see test)."""
    return (
        # FY2024 filing: 당기 flows + 당기/전기 balances and 전기 flows.
        flow("revenue", "1200", END_2024, start=START_2024),
        flow("gross_profit", "480", END_2024, start=START_2024),
        flow("net_income", "210", END_2024, start=START_2024),
        flow("operating_cash_flow", cfo_2024, END_2024, start=START_2024),
        obs("total_assets", "2200", END_2024),
        obs("total_equity", "1000", END_2024),
        obs("total_liabilities", "1200", END_2024),
        obs("current_assets", "340", END_2024),
        obs("current_liabilities", "160", END_2024),
        flow("revenue", "1000", END_2023, start=START_2023, role="comparative"),
        flow("gross_profit", "380", END_2023, start=START_2023, role="comparative"),
        flow("net_income", "162", END_2023, start=START_2023, role="comparative"),
        obs("total_assets", "2000", END_2023, role="comparative"),
        obs("total_equity", "800", END_2023, role="comparative"),
        obs("total_liabilities", "1200", END_2023, role="comparative"),
        obs("current_assets", "300", END_2023, role="comparative"),
        obs("current_liabilities", "150", END_2023, role="comparative"),
        # FY2023 filing: 전기(2022) balance, needed for prior-year averages.
        obs("total_assets", "1600", END_2022, role="comparative", receipt_no=RECEIPT_2023),
    )


def test_fscore_fixture_ratio_hand_verification() -> None:
    """Hand-verify the ratio math the 8-point fixture relies on."""
    avg_assets_cur = (Decimal("2000") + Decimal("2200")) / 2
    avg_assets_prior = (Decimal("1600") + Decimal("2000")) / 2
    assert avg_assets_cur == Decimal("2100")
    assert avg_assets_prior == Decimal("1800")
    assert Decimal("210") / avg_assets_cur == Decimal("0.1")  # ROA current > 0
    assert Decimal("162") / avg_assets_prior == Decimal("0.09")  # ROA prior
    assert Decimal("0.1") > Decimal("0.09")  # ROA improving
    assert Decimal("1200") / Decimal("1000") == Decimal("1.2")  # debt ratio cur
    assert Decimal("1200") / Decimal("800") == Decimal("1.5")  # debt ratio prior
    assert Decimal("1.2") < Decimal("1.5")  # leverage declining
    assert Decimal("340") / Decimal("160") == Decimal("2.125")  # current ratio cur
    assert Decimal("300") / Decimal("150") == Decimal("2")  # current ratio prior
    assert Decimal("2.125") > Decimal("2")  # liquidity improving
    assert Decimal("480") / Decimal("1200") == Decimal("0.4")  # gross margin cur
    assert Decimal("380") / Decimal("1000") == Decimal("0.38")  # gross margin prior
    assert Decimal("0.4") > Decimal("0.38")  # margin improving
    turnover_cur = Decimal("1200") / avg_assets_cur
    turnover_prior = Decimal("1000") / avg_assets_prior
    assert turnover_cur > turnover_prior  # 4/7 > 5/9 (36 > 35)
    assert Decimal("250") > Decimal("0")  # CFO positive
    assert Decimal("250") > Decimal("210")  # CFO above net income


def test_fscore_full_marks() -> None:
    context = ctx(*fscore_metrics())
    items = {code: DEFS[code].compute(context) for code in F_SCORE_ITEM_CODES}
    assert all(item.status == "ok" for item in items.values())
    assert all(item.value == Decimal(1) for item in items.values())
    assert all(item.unit == "boolean" for item in items.values())
    result = DEFS["piotroski_f_score"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal(8)
    assert result.unit == "score"
    assert result.effective_date == END_2024
    # Evidence spans both filings (2022 balances come from the FY2023 filing).
    assert result.evidence_ids == (RECEIPT_2023, RECEIPT_2024)


def test_fscore_per_item_evidence() -> None:
    context = ctx(*fscore_metrics())
    # CFO>0 uses only the current-year flow from the FY2024 filing.
    assert DEFS["f_cfo_positive"].compute(context).evidence_ids == (RECEIPT_2024,)
    # ROA improving also needs the 2022 balance from the FY2023 filing.
    assert DEFS["f_roa_improving"].compute(context).evidence_ids == (
        RECEIPT_2023,
        RECEIPT_2024,
    )


def test_fscore_one_item_fails() -> None:
    # CFO 200 > 0 (item 2 holds) but 200 < net_income 210 (item 4 fails).
    context = ctx(*fscore_metrics(cfo_2024="200"))
    assert DEFS["f_cfo_positive"].compute(context).value == Decimal(1)
    assert DEFS["f_cfo_above_net_income"].compute(context).value == Decimal(0)
    result = DEFS["piotroski_f_score"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal(7)


def test_fscore_missing_comparison_year() -> None:
    # Acceptance case: current-year data only -> every comparison item is
    # missing and the score is missing (NO partial scoring).
    context = ctx(
        flow("revenue", "1200", END_2024, start=START_2024),
        flow("gross_profit", "480", END_2024, start=START_2024),
        flow("net_income", "210", END_2024, start=START_2024),
        flow("operating_cash_flow", "250", END_2024, start=START_2024),
        obs("total_assets", "2200", END_2024),
        obs("total_equity", "1000", END_2024),
        obs("total_liabilities", "1200", END_2024),
        obs("current_assets", "340", END_2024),
        obs("current_liabilities", "160", END_2024),
    )
    # Current-year-only items still evaluate on their own.
    assert DEFS["f_cfo_positive"].compute(context).status == "ok"
    assert DEFS["f_cfo_above_net_income"].compute(context).status == "ok"
    # ROA>0 needs the average balance sheet -> prior end missing.
    roa_item = DEFS["f_roa_positive"].compute(context)
    assert roa_item.status == "missing"
    assert roa_item.reason_code == REASON_MISSING_PRIOR_PERIOD
    # All comparison items are missing for the same reason.
    for code in (
        "f_roa_improving",
        "f_debt_ratio_declining",
        "f_current_ratio_improving",
        "f_gross_margin_improving",
        "f_asset_turnover_improving",
    ):
        item = DEFS[code].compute(context)
        assert item.status == "missing"
        assert item.reason_code == REASON_MISSING_PRIOR_PERIOD
    result = DEFS["piotroski_f_score"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_PRIOR_PERIOD
    assert result.value is None


def test_fscore_financial_sector_not_applicable() -> None:
    # KSIC 641 = 은행 (division 64): leverage/liquidity items are not_applicable
    # (catalog A sector policy), so the aggregate is not_applicable as well.
    context = ctx(*fscore_metrics(), industry_code="641")
    leverage_item = DEFS["f_debt_ratio_declining"].compute(context)
    liquidity_item = DEFS["f_current_ratio_improving"].compute(context)
    assert leverage_item.status == "not_applicable"
    assert leverage_item.reason_code == REASON_NOT_APPLICABLE_SECTOR
    assert liquidity_item.status == "not_applicable"
    assert liquidity_item.reason_code == REASON_NOT_APPLICABLE_SECTOR
    # Non-leverage items still evaluate for financial firms.
    assert DEFS["f_roa_positive"].compute(context).status == "ok"
    result = DEFS["piotroski_f_score"].compute(context)
    assert result.status == "not_applicable"
    assert result.reason_code == REASON_NOT_APPLICABLE_SECTOR
    assert result.value is None


def test_fscore_no_annual_flows_is_missing() -> None:
    context = ctx(obs("total_assets", "2200", END_2024), obs("total_assets", "2000", END_2023))
    result = DEFS["piotroski_f_score"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_METRIC


def test_fscore_item_invalid_input_propagates() -> None:
    # Conflicting current-year revenue -> gross margin invalid_input -> the
    # item and the aggregate share that status (never a silent pick).
    context = ctx(
        *fscore_metrics(),
        flow("revenue", "9999", END_2024, start=START_2024, receipt_no=RECEIPT_2023),
    )
    item = DEFS["f_gross_margin_improving"].compute(context)
    assert item.status == "invalid_input"
    assert item.reason_code == REASON_CONFLICTING_VALUES
    result = DEFS["piotroski_f_score"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_CONFLICTING_VALUES


# --- Cross-cutting policies --------------------------------------------------------


def test_catalog_b_shape_matches_engine_contract() -> None:
    assert CATALOG_B_CODES == (
        "revenue_year_over_year_growth",
        "operating_profit_year_over_year_growth",
        "net_income_year_over_year_growth",
        "revenue_compound_annual_growth_rate_3year",
        "operating_cash_flow",
        "free_cash_flow",
        "operating_cash_flow_to_net_income",
        "price_to_earnings_ratio",
        "price_to_book_ratio",
        "price_to_sales_ratio",
        "price_to_cash_flow_ratio",
        *F_SCORE_ITEM_CODES,
        "piotroski_f_score",
    )
    assert FORMULA_SET_VERSION == "1"  # catalogs A and B are one formula set
    for definition in CATALOG_B:
        assert isinstance(definition.code, str)
        assert definition.version == FORMULA_SET_VERSION
        assert callable(definition.compute)


def test_compute_company_indicators_runs_whole_catalog_b() -> None:
    context = ctx(
        *fscore_metrics(),
        flow("operating_profit", "150", END_2024, start=START_2024),
        flow("operating_profit", "100", END_2023, start=START_2023, role="comparative"),
        flow("purchase_of_property_plant_and_equipment", "-80", END_2024, start=START_2024),
        flow("revenue", "800", END_2021, start=START_2021, receipt_no=RECEIPT_2022),
        market=(mkt("5000"),),
    )
    results = compute_company_indicators(context, CATALOG_B)
    assert [r.code for r in results] == list(CATALOG_B_CODES)
    assert all(r.status == "ok" for r in results), [
        (r.code, r.status, r.reason_code) for r in results
    ]


# --- Integration: AccountResolver -> metric_observations -> formulas B ------------


def make_fact(
    *,
    statement_kind: str,
    source_account_id: str,
    account_name: str,
    amount: str,
    period_end: date,
    period_start: date | None,
    period_role: str = "current",
    receipt_no: str = RECEIPT_2024,
) -> FinancialFact:
    return FinancialFact(
        corporation_id=CorporationId(1),
        receipt_no=receipt_no,
        report_code="11011",
        business_year=2024,
        statement_scope="CFS",
        statement_kind=statement_kind,
        source_account_id=source_account_id,
        account_name=account_name,
        account_detail=None,
        value_semantics="instant" if statement_kind == "BS" else "annual",
        period_role=period_role,
        period_start=period_start,
        period_end=period_end,
        amount=Decimal(amount),
        currency="KRW",
        unit_multiplier=1,
        source_value_text=amount,
    )


def test_end_to_end_from_facts_to_fcf_and_yoy() -> None:
    facts = [
        make_fact(
            statement_kind="IS",
            source_account_id="ifrs-full_Revenue",
            account_name="매출액",
            amount="1200",
            period_end=END_2024,
            period_start=START_2024,
        ),
        make_fact(
            statement_kind="IS",
            source_account_id="ifrs-full_Revenue",
            account_name="매출액",
            amount="1000",
            period_end=END_2023,
            period_start=START_2023,
            period_role="comparative",
        ),
        make_fact(
            statement_kind="CF",
            source_account_id="ifrs-full_CashFlowsFromUsedInOperatingActivities",
            account_name="영업활동현금흐름",
            amount="250",
            period_end=END_2024,
            period_start=START_2024,
        ),
        make_fact(
            statement_kind="CF",
            source_account_id=CAPEX_STD_ID,
            account_name="유형자산의 취득",
            amount="-80",
            period_end=END_2024,
            period_start=START_2024,
        ),
    ]
    resolutions = AccountResolver().resolve(facts)
    assert all(r.status == "resolved" for r in resolutions)
    context = ctx(*metric_observations(resolutions))
    assert DEFS["free_cash_flow"].compute(context).value == Decimal("170")
    assert DEFS["revenue_year_over_year_growth"].compute(context).value == Decimal("0.2")
