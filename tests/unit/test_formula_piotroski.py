"""Piotroski F-score tests (8 items, two consecutive annual periods) plus the
catalog-B cross-cutting/whole-catalog tests, since exercising the full
CATALOG_B run needs the piotroski fixture below to make every item resolve.
"""

from decimal import Decimal

from mystock.compute.catalog import CATALOG_B, CATALOG_B_CODES, F_SCORE_ITEM_CODES
from mystock.compute.context import MetricObservation, compute_company_indicators
from mystock.compute.terms import (
    FORMULA_SET_VERSION,
    REASON_CONFLICTING_VALUES,
    REASON_MISSING_METRIC,
    REASON_MISSING_PRIOR_PERIOD,
    REASON_NOT_APPLICABLE_SECTOR,
)
from tests.unit.formula_fixtures_b import (
    DEFS,
    END_2021,
    END_2022,
    END_2023,
    END_2024,
    RECEIPT_2022,
    RECEIPT_2023,
    RECEIPT_2024,
    START_2021,
    START_2023,
    START_2024,
)
from tests.unit.formula_fixtures_b import ctx as ctx_b
from tests.unit.formula_fixtures_b import flow as flow_b
from tests.unit.formula_fixtures_b import mkt as mkt_b
from tests.unit.formula_fixtures_b import obs as obs_b


def fscore_metrics(cfo_2024: str = "250") -> tuple[MetricObservation, ...]:
    """Two-year fixture, hand-calibrated so every item scores 1 (see test)."""
    return (
        # FY2024 filing: 당기 flows + 당기/전기 balances and 전기 flows.
        flow_b("revenue", "1200", END_2024, start=START_2024),
        flow_b("gross_profit", "480", END_2024, start=START_2024),
        flow_b("net_income", "210", END_2024, start=START_2024),
        flow_b("operating_cash_flow", cfo_2024, END_2024, start=START_2024),
        obs_b("total_assets", "2200", END_2024),
        obs_b("total_equity", "1000", END_2024),
        obs_b("total_liabilities", "1200", END_2024),
        obs_b("current_assets", "340", END_2024),
        obs_b("current_liabilities", "160", END_2024),
        flow_b("revenue", "1000", END_2023, start=START_2023, role="comparative"),
        flow_b("gross_profit", "380", END_2023, start=START_2023, role="comparative"),
        flow_b("net_income", "162", END_2023, start=START_2023, role="comparative"),
        obs_b("total_assets", "2000", END_2023, role="comparative"),
        obs_b("total_equity", "800", END_2023, role="comparative"),
        obs_b("total_liabilities", "1200", END_2023, role="comparative"),
        obs_b("current_assets", "300", END_2023, role="comparative"),
        obs_b("current_liabilities", "150", END_2023, role="comparative"),
        # FY2023 filing: 전기(2022) balance, needed for prior-year averages.
        obs_b("total_assets", "1600", END_2022, role="comparative", receipt_no=RECEIPT_2023),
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
    context = ctx_b(*fscore_metrics())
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
    context = ctx_b(*fscore_metrics())
    # CFO>0 uses only the current-year flow from the FY2024 filing.
    assert DEFS["f_cfo_positive"].compute(context).evidence_ids == (RECEIPT_2024,)
    # ROA improving also needs the 2022 balance from the FY2023 filing.
    assert DEFS["f_roa_improving"].compute(context).evidence_ids == (
        RECEIPT_2023,
        RECEIPT_2024,
    )


def test_fscore_one_item_fails() -> None:
    # CFO 200 > 0 (item 2 holds) but 200 < net_income 210 (item 4 fails).
    context = ctx_b(*fscore_metrics(cfo_2024="200"))
    assert DEFS["f_cfo_positive"].compute(context).value == Decimal(1)
    assert DEFS["f_cfo_above_net_income"].compute(context).value == Decimal(0)
    result = DEFS["piotroski_f_score"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal(7)


def test_fscore_missing_comparison_year() -> None:
    # Acceptance case: current-year data only -> every comparison item is
    # missing and the score is missing (NO partial scoring).
    context = ctx_b(
        flow_b("revenue", "1200", END_2024, start=START_2024),
        flow_b("gross_profit", "480", END_2024, start=START_2024),
        flow_b("net_income", "210", END_2024, start=START_2024),
        flow_b("operating_cash_flow", "250", END_2024, start=START_2024),
        obs_b("total_assets", "2200", END_2024),
        obs_b("total_equity", "1000", END_2024),
        obs_b("total_liabilities", "1200", END_2024),
        obs_b("current_assets", "340", END_2024),
        obs_b("current_liabilities", "160", END_2024),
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
    context = ctx_b(*fscore_metrics(), industry_code="641")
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
    context = ctx_b(
        obs_b("total_assets", "2200", END_2024), obs_b("total_assets", "2000", END_2023)
    )
    result = DEFS["piotroski_f_score"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_METRIC


def test_fscore_item_invalid_input_propagates() -> None:
    # Conflicting current-year revenue -> gross margin invalid_input -> the
    # item and the aggregate share that status (never a silent pick).
    context = ctx_b(
        *fscore_metrics(),
        flow_b("revenue", "9999", END_2024, start=START_2024, receipt_no=RECEIPT_2023),
    )
    item = DEFS["f_gross_margin_improving"].compute(context)
    assert item.status == "invalid_input"
    assert item.reason_code == REASON_CONFLICTING_VALUES
    result = DEFS["piotroski_f_score"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_CONFLICTING_VALUES


# --- Cross-cutting policies (catalog B, whole-catalog run) -------------------------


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
    context = ctx_b(
        *fscore_metrics(),
        flow_b("operating_profit", "150", END_2024, start=START_2024),
        flow_b("operating_profit", "100", END_2023, start=START_2023, role="comparative"),
        flow_b("purchase_of_property_plant_and_equipment", "-80", END_2024, start=START_2024),
        flow_b("revenue", "800", END_2021, start=START_2021, receipt_no=RECEIPT_2022),
        market=(mkt_b("5000"),),
    )
    results = compute_company_indicators(context, CATALOG_B)
    assert [r.code for r in results] == list(CATALOG_B_CODES)
    assert all(r.status == "ok" for r in results), [
        (r.code, r.status, r.reason_code) for r in results
    ]
