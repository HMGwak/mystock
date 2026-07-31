"""Domain record tests: NewTypes, literal domains, frozen dataclasses, Decimal."""

import dataclasses
from datetime import date
from decimal import Decimal
from typing import get_args

import pytest

from mystock.domain import (
    CorporationId,
    CorporationProfile,
    FinancialFact,
    IndicatorStatus,
    MarketPoint,
    RawFileId,
    ReportCode,
    SecurityId,
    SourceName,
    StatementScope,
    ValueSemantics,
)


def test_newtypes_behave_as_int() -> None:
    corporation_id = CorporationId(42)
    assert isinstance(corporation_id, int)
    assert corporation_id == 42
    assert corporation_id + 1 == 43
    assert isinstance(SecurityId(7), int)
    assert isinstance(RawFileId(1), int)


def test_literal_domains_match_spec() -> None:
    assert set(get_args(ReportCode)) == {"11013", "11012", "11014", "11011"}
    assert set(get_args(StatementScope)) == {"CFS", "OFS"}
    assert set(get_args(SourceName)) == {"dart", "market"}
    assert set(get_args(ValueSemantics)) == {"instant", "quarter", "ytd", "annual", "unknown"}
    assert set(get_args(IndicatorStatus)) == {"ok", "missing", "not_applicable", "invalid_input"}


def _fact() -> FinancialFact:
    return FinancialFact(
        corporation_id=CorporationId(1),
        receipt_no="20240401000001",
        report_code="11011",
        business_year=2023,
        statement_scope="CFS",
        statement_kind="BS",
        source_account_id="ifrs-full_Assets",
        account_name="자산총계",
        account_detail=None,
        value_semantics="instant",
        period_role="current",
        period_start=None,
        period_end=date(2023, 12, 31),
        amount=Decimal("400000000000"),
        currency="KRW",
        unit_multiplier=1000,
        source_value_text="400,000,000",
    )


def test_financial_fact_is_frozen() -> None:
    fact = _fact()
    with pytest.raises(dataclasses.FrozenInstanceError):
        fact.amount = Decimal("1")  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        fact.receipt_no = "x"  # type: ignore[misc]


def test_financial_fact_decimal_amount_is_exact() -> None:
    fact = _fact()
    assert isinstance(fact.amount, Decimal)
    assert fact.amount == Decimal("400000000000")
    assert fact.amount * fact.unit_multiplier == Decimal("400000000000000")
    assert fact == _fact()
    assert hash(fact) == hash(_fact())


def test_market_point_is_frozen_and_decimal() -> None:
    point = MarketPoint(
        security_id=SecurityId(10),
        trade_date=date(2026, 7, 29),
        close=Decimal("71500"),
        market_cap=Decimal("426965000000000"),
        listed_shares=Decimal("5969782550"),
    )
    assert point.currency == "KRW"
    assert point.source == "market"
    assert isinstance(point.market_cap, Decimal)
    with pytest.raises(dataclasses.FrozenInstanceError):
        point.close = Decimal("0")  # type: ignore[misc]

    ohlcv_only = MarketPoint(
        security_id=SecurityId(10),
        trade_date=date(2026, 7, 29),
        close=Decimal("71500"),
        market_cap=None,
        listed_shares=None,
    )
    assert ohlcv_only.market_cap is None
    assert ohlcv_only.listed_shares is None


def test_corporation_profile_is_frozen() -> None:
    profile = CorporationProfile(
        corporation_id=CorporationId(1),
        corp_code="00126380",
        name="삼성전자",
        corp_class="Y",
        industry_code="26111",
        fiscal_month=12,
    )
    assert profile.corp_code == "00126380"
    with pytest.raises(dataclasses.FrozenInstanceError):
        profile.name = "other"  # type: ignore[misc]

    minimal = CorporationProfile(
        corporation_id=CorporationId(2),
        corp_code="00000001",
        name="미상장법인",
        corp_class=None,
        industry_code=None,
        fiscal_month=None,
    )
    assert minimal.fiscal_month is None
