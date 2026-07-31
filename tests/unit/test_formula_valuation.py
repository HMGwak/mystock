"""Valuation formula tests: PER/PBR/PSR/PCR (compute/l2a/formula/price/valuation/).

Current point-in-time only: these combine a financial-statement flow/balance
with the latest available market observation (marcap). Expected values are
hand-calculated Decimals.
"""

from datetime import date
from decimal import Decimal

from mystock.compute.terms import (
    REASON_CONFLICTING_VALUES,
    REASON_INVALID_MARKET_CAP,
    REASON_MISSING_MARKET_DATA,
    REASON_MISSING_METRIC,
    REASON_NEGATIVE_DENOMINATOR,
    REASON_ZERO_DENOMINATOR,
)
from tests.unit.formula_fixtures_b import DEFS, END_2024, RECEIPT_2024, START_2024, TRADE_DATE
from tests.unit.formula_fixtures_b import ctx as ctx_b
from tests.unit.formula_fixtures_b import flow as flow_b
from tests.unit.formula_fixtures_b import mkt as mkt_b
from tests.unit.formula_fixtures_b import obs as obs_b


def test_per_hand_calculated() -> None:
    context = ctx_b(
        flow_b("net_income", "250", END_2024, start=START_2024),
        market=(mkt_b("5000"),),
    )
    result = DEFS["price_to_earnings_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("20")  # 5000 / 250
    assert result.effective_date == TRADE_DATE  # the marcap date is what PER describes
    assert result.evidence_ids == (RECEIPT_2024,)


def test_pbr_hand_calculated() -> None:
    context = ctx_b(obs_b("total_equity", "2500", END_2024), market=(mkt_b("5000"),))
    result = DEFS["price_to_book_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("2")


def test_psr_hand_calculated() -> None:
    context = ctx_b(
        flow_b("revenue", "10000", END_2024, start=START_2024),
        market=(mkt_b("5000"),),
    )
    result = DEFS["price_to_sales_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("0.5")


def test_pcr_hand_calculated() -> None:
    context = ctx_b(
        flow_b("operating_cash_flow", "500", END_2024, start=START_2024),
        market=(mkt_b("5000"),),
    )
    result = DEFS["price_to_cash_flow_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("10")


def test_per_negative_earnings_is_missing() -> None:
    # Acceptance case: a negative-earnings PER is meaningless -> missing (never
    # a negative multiple, never invalid_input - a legitimate economic state).
    context = ctx_b(
        flow_b("net_income", "-250", END_2024, start=START_2024),
        market=(mkt_b("5000"),),
    )
    result = DEFS["price_to_earnings_ratio"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_NEGATIVE_DENOMINATOR
    assert result.value is None


def test_per_zero_earnings_is_missing() -> None:
    context = ctx_b(
        flow_b("net_income", "0", END_2024, start=START_2024),
        market=(mkt_b("5000"),),
    )
    result = DEFS["price_to_earnings_ratio"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_ZERO_DENOMINATOR


def test_pbr_negative_equity_is_missing() -> None:
    # Adversarial: capital impairment -> PBR meaningless -> missing.
    context = ctx_b(obs_b("total_equity", "-2500", END_2024), market=(mkt_b("5000"),))
    result = DEFS["price_to_book_ratio"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_NEGATIVE_DENOMINATOR


def test_pcr_negative_operating_cf_is_missing() -> None:
    context = ctx_b(
        flow_b("operating_cash_flow", "-500", END_2024, start=START_2024),
        market=(mkt_b("5000"),),
    )
    result = DEFS["price_to_cash_flow_ratio"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_NEGATIVE_DENOMINATOR


def test_valuation_missing_market_data() -> None:
    context = ctx_b(flow_b("net_income", "250", END_2024, start=START_2024))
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
    context = ctx_b(
        flow_b("net_income", "250", END_2024, start=START_2024),
        market=(mkt_b(None),),
    )
    result = DEFS["price_to_earnings_ratio"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_MARKET_DATA


def test_valuation_uses_latest_marcap_point() -> None:
    context = ctx_b(
        flow_b("net_income", "250", END_2024, start=START_2024),
        market=(mkt_b("4000", date(2025, 5, 31)), mkt_b("5000", TRADE_DATE)),
    )
    result = DEFS["price_to_earnings_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("20")
    assert result.effective_date == TRADE_DATE


def test_valuation_skips_ohlcv_point_for_older_marcap() -> None:
    context = ctx_b(
        flow_b("net_income", "250", END_2024, start=START_2024),
        market=(mkt_b("5000", date(2025, 5, 31)), mkt_b(None, TRADE_DATE)),
    )
    result = DEFS["price_to_earnings_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("20")
    assert result.effective_date == date(2025, 5, 31)


def test_valuation_conflicting_marcap_same_date_is_invalid_input() -> None:
    context = ctx_b(
        flow_b("net_income", "250", END_2024, start=START_2024),
        market=(mkt_b("5000"), mkt_b("5001")),
    )
    result = DEFS["price_to_earnings_ratio"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_CONFLICTING_VALUES


def test_valuation_nonpositive_marcap_is_invalid_input() -> None:
    for market_cap in ("0", "-5000"):
        context = ctx_b(
            flow_b("net_income", "250", END_2024, start=START_2024),
            market=(mkt_b(market_cap),),
        )
        result = DEFS["price_to_earnings_ratio"].compute(context)
        assert result.status == "invalid_input"
        assert result.reason_code == REASON_INVALID_MARKET_CAP


def test_valuation_missing_denominator_metric() -> None:
    context = ctx_b(market=(mkt_b("5000"),))
    result = DEFS["price_to_earnings_ratio"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_METRIC
