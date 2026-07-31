"""Formula statements tests: profitability/solvency/efficiency (catalog A) plus
growth and cash-flow (catalog B) - everything under
compute/l2a/formula/statements/. Valuation and Piotroski have their own files
(test_formula_valuation.py, test_formula_piotroski.py) since they map to
formula/price/ and the F-score subtree respectively.

All cases are annual basis. Expected values are hand-calculated Decimals;
repeating results are asserted against the identical Decimal division/power,
which is deterministic under the default decimal context (precision 28).
"""

import logging
from datetime import date, datetime
from decimal import Decimal

import pytest

from mystock.compute.account_mapping import AccountResolver, CanonicalMetric
from mystock.compute.catalog import CATALOG_A, CATALOG_A_CODES
from mystock.compute.context import (
    IndicatorContext,
    MetricObservation,
    SnapshotSpec,
    Subject,
    compute_company_indicators,
    metric_observations,
)
from mystock.compute.definitions import RatioDefinition
from mystock.compute.terms import (
    BASIS_ANNUAL,
    FORMULA_SET_VERSION,
    REASON_CONFLICTING_VALUES,
    REASON_INCOMPATIBLE_DURATION,
    REASON_MISSING_METRIC,
    REASON_MISSING_PRIOR_PERIOD,
    REASON_NEGATIVE_DENOMINATOR,
    REASON_NEGATIVE_FLOW_VALUE,
    REASON_NOT_APPLICABLE_SECTOR,
    REASON_ZERO_DENOMINATOR,
    UNIT_RATIO,
)
from mystock.domain import CorporationId, FinancialFact, ValueSemantics
from tests.unit.formula_fixtures_b import (
    CAPEX_STD_ID,
    END_2021,
    END_2022,
    END_2023,
    END_2024,
    RECEIPT_2022,
    RECEIPT_2023,
    RECEIPT_2024,
    START_2021,
    START_2022,
    START_2023,
    START_2024,
)
from tests.unit.formula_fixtures_b import DEFS as DEFS_B
from tests.unit.formula_fixtures_b import ctx as ctx_b
from tests.unit.formula_fixtures_b import flow as flow_b
from tests.unit.formula_fixtures_b import obs as obs_b

DEFS_A: dict[str, RatioDefinition] = {d.code: d for d in CATALOG_A}

CURRENT_END = date(2024, 12, 31)
PRIOR_END = date(2023, 12, 31)  # gap to CURRENT_END = 366 days (within 300-400)
YEAR_START = date(2024, 1, 1)
SNAPSHOT_A = SnapshotSpec(
    available_as_of=datetime(2025, 6, 1), ingested_through=datetime(2025, 6, 1)
)


def obs_a(
    metric: CanonicalMetric,
    value: str,
    period_end: date,
    *,
    semantics: ValueSemantics = "instant",
    role: str = "current",
    receipt_no: str = "20250101000001",
) -> MetricObservation:
    return MetricObservation(
        metric=metric,
        value=Decimal(value),
        value_semantics=semantics,
        period_role=role,
        period_start=YEAR_START if semantics != "instant" else None,
        period_end=period_end,
        currency="KRW",
        receipt_no=receipt_no,
    )


def flow_a(
    metric: CanonicalMetric,
    value: str,
    period_end: date = CURRENT_END,
    *,
    role: str = "current",
    receipt_no: str = "20250101000001",
) -> MetricObservation:
    return obs_a(metric, value, period_end, semantics="annual", role=role, receipt_no=receipt_no)


def ctx_a(*metrics: MetricObservation, industry_code: str | None = "26") -> IndicatorContext:
    # KSIC 26 = electronic components manufacturing (non-financial).
    return IndicatorContext(
        subject=Subject(CorporationId(1)),
        industry_code=industry_code,
        fiscal_month=12,
        snapshot=SNAPSHOT_A,
        metrics=metrics,
    )


# --- roe: 당기순이익 / 평균자본 -------------------------------------------------


def test_roe_hand_calculated() -> None:
    context = ctx_a(
        flow_a("net_income", "120"),
        obs_a("total_equity", "1000", CURRENT_END),
        obs_a("total_equity", "800", PRIOR_END, role="comparative"),
    )
    result = DEFS_A["return_on_equity"].compute(context)
    # Average rule verified explicitly: (전기말 800 + 당기말 1000) / 2 = 900.
    expected_avg_equity = (Decimal("800") + Decimal("1000")) / 2
    assert expected_avg_equity == Decimal("900")
    assert result.status == "ok"
    assert result.value == Decimal("120") / expected_avg_equity
    assert result.value == Decimal("120") / Decimal("900")
    assert result.effective_date == CURRENT_END
    assert result.basis == BASIS_ANNUAL
    assert result.unit == UNIT_RATIO


def test_roe_negative_net_income_stays_ok() -> None:
    context = ctx_a(
        flow_a("net_income", "-50"),
        obs_a("total_equity", "1000", CURRENT_END),
        obs_a("total_equity", "800", PRIOR_END),
    )
    result = DEFS_A["return_on_equity"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("-50") / Decimal("900")


def test_roe_prior_equity_missing() -> None:
    context = ctx_a(flow_a("net_income", "120"), obs_a("total_equity", "1000", CURRENT_END))
    result = DEFS_A["return_on_equity"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_PRIOR_PERIOD
    assert result.value is None


def test_roe_quarter_end_instant_is_not_a_prior() -> None:
    # A Q3 instant (gap ~92 days) must never be averaged as the prior annual end.
    context = ctx_a(
        flow_a("net_income", "120"),
        obs_a("total_equity", "1000", CURRENT_END),
        obs_a("total_equity", "950", date(2024, 9, 30)),
    )
    result = DEFS_A["return_on_equity"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_PRIOR_PERIOD


def test_roe_skips_semiannual_instant_for_year_ago_prior() -> None:
    # Half-year instant (184d gap) is excluded; the 366d-gap year end wins.
    context = ctx_a(
        flow_a("net_income", "120"),
        obs_a("total_equity", "1000", CURRENT_END),
        obs_a("total_equity", "900", date(2024, 6, 30)),
        obs_a("total_equity", "800", PRIOR_END, role="comparative"),
    )
    result = DEFS_A["return_on_equity"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("120") / Decimal("900")


def test_roe_zero_average_equity_is_missing() -> None:
    # QA failure case: equity = 0 -> missing + reason_code, never 0/0 = 0.
    context = ctx_a(
        flow_a("net_income", "120"),
        obs_a("total_equity", "0", CURRENT_END),
        obs_a("total_equity", "0", PRIOR_END),
    )
    result = DEFS_A["return_on_equity"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_ZERO_DENOMINATOR


def test_roe_negative_equity_is_invalid_input() -> None:
    # Adversarial: capital impairment makes the ratio meaningless.
    context = ctx_a(
        flow_a("net_income", "120"),
        obs_a("total_equity", "-1000", CURRENT_END),
        obs_a("total_equity", "-800", PRIOR_END),
    )
    result = DEFS_A["return_on_equity"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_NEGATIVE_DENOMINATOR


def test_roe_missing_net_income() -> None:
    context = ctx_a(
        obs_a("total_equity", "1000", CURRENT_END), obs_a("total_equity", "800", PRIOR_END)
    )
    result = DEFS_A["return_on_equity"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_METRIC


def test_roe_quarterly_flow_never_used() -> None:
    # Only a quarterly net_income exists -> no annual flow -> missing (no TTM).
    context = ctx_a(
        obs_a("net_income", "90", date(2024, 9, 30), semantics="quarter"),
        obs_a("total_equity", "1000", CURRENT_END),
        obs_a("total_equity", "800", PRIOR_END),
    )
    result = DEFS_A["return_on_equity"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_METRIC


# --- roa: 당기순이익 / 평균자산 -------------------------------------------------


def test_roa_hand_calculated() -> None:
    context = ctx_a(
        flow_a("net_income", "60"),
        obs_a("total_assets", "2000", CURRENT_END),
        obs_a("total_assets", "1600", PRIOR_END),
    )
    result = DEFS_A["return_on_assets"].compute(context)
    assert (Decimal("1600") + Decimal("2000")) / 2 == Decimal("1800")
    assert result.status == "ok"
    assert result.value == Decimal("60") / Decimal("1800")


def test_roa_prior_assets_missing() -> None:
    context = ctx_a(flow_a("net_income", "60"), obs_a("total_assets", "2000", CURRENT_END))
    result = DEFS_A["return_on_assets"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_PRIOR_PERIOD


# --- operating_margin / net_margin / gross_margin -------------------------------


def test_operating_margin_hand_calculated() -> None:
    context = ctx_a(flow_a("operating_profit", "150"), flow_a("revenue", "1000"))
    result = DEFS_A["operating_profit_margin"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("0.15")


def test_operating_margin_loss() -> None:
    context = ctx_a(flow_a("operating_profit", "-20"), flow_a("revenue", "400"))
    result = DEFS_A["operating_profit_margin"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("-0.05")


def test_net_margin_hand_calculated() -> None:
    context = ctx_a(flow_a("net_income", "75"), flow_a("revenue", "1500"))
    result = DEFS_A["net_profit_margin"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("0.05")


def test_net_margin_zero_revenue_is_missing() -> None:
    context = ctx_a(flow_a("net_income", "75"), flow_a("revenue", "0"))
    result = DEFS_A["net_profit_margin"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_ZERO_DENOMINATOR


def test_gross_margin_hand_calculated() -> None:
    context = ctx_a(flow_a("gross_profit", "400"), flow_a("revenue", "1000"))
    result = DEFS_A["gross_profit_margin"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("0.4")


def test_gross_margin_missing_gross_profit() -> None:
    context = ctx_a(flow_a("revenue", "1000"))
    result = DEFS_A["gross_profit_margin"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_METRIC


def test_margins_use_latest_annual_flow_when_two_years_present() -> None:
    # Comparative (전기) annual flow of a later filing competes on period_end.
    context = ctx_a(
        flow_a("revenue", "1000", CURRENT_END),
        flow_a("revenue", "800", PRIOR_END, role="comparative"),
        flow_a("operating_profit", "150", CURRENT_END),
        flow_a("operating_profit", "80", PRIOR_END, role="comparative"),
    )
    result = DEFS_A["operating_profit_margin"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("0.15")
    assert result.effective_date == CURRENT_END


# --- debt_ratio: 부채총계 / 자본총계 ---------------------------------------------


def test_debt_ratio_hand_calculated() -> None:
    context = ctx_a(
        obs_a("total_liabilities", "600", CURRENT_END),
        obs_a("total_equity", "400", CURRENT_END),
    )
    result = DEFS_A["debt_to_equity_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("1.5")


def test_debt_ratio_zero_equity_is_missing() -> None:
    context = ctx_a(
        obs_a("total_liabilities", "600", CURRENT_END),
        obs_a("total_equity", "0", CURRENT_END),
    )
    result = DEFS_A["debt_to_equity_ratio"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_ZERO_DENOMINATOR


def test_debt_ratio_financial_sector_not_applicable() -> None:
    # KSIC 641 = 은행 (division 64).
    context = ctx_a(
        obs_a("total_liabilities", "600", CURRENT_END),
        obs_a("total_equity", "400", CURRENT_END),
        industry_code="641",
    )
    result = DEFS_A["debt_to_equity_ratio"].compute(context)
    assert result.status == "not_applicable"
    assert result.reason_code == REASON_NOT_APPLICABLE_SECTOR
    assert result.value is None


# --- current_ratio: 유동자산 / 유동부채 ------------------------------------------


def test_current_ratio_hand_calculated() -> None:
    context = ctx_a(
        obs_a("current_assets", "300", CURRENT_END),
        obs_a("current_liabilities", "150", CURRENT_END),
    )
    result = DEFS_A["current_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("2")


def test_current_ratio_financial_sector_not_applicable() -> None:
    context = ctx_a(
        obs_a("current_assets", "300", CURRENT_END),
        obs_a("current_liabilities", "150", CURRENT_END),
        industry_code="662",  # division 66 = 금융 보조업
    )
    result = DEFS_A["current_ratio"].compute(context)
    assert result.status == "not_applicable"
    assert result.reason_code == REASON_NOT_APPLICABLE_SECTOR


# --- interest_coverage: 영업이익 / 이자비용 --------------------------------------


def test_interest_coverage_hand_calculated() -> None:
    context = ctx_a(flow_a("operating_profit", "200"), flow_a("finance_costs", "25"))
    result = DEFS_A["interest_coverage_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("8")


def test_interest_coverage_zero_expense_is_missing() -> None:
    # Coverage is undefined at zero interest expense; never substitute 0.
    context = ctx_a(flow_a("operating_profit", "200"), flow_a("finance_costs", "0"))
    result = DEFS_A["interest_coverage_ratio"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_ZERO_DENOMINATOR


def test_interest_coverage_financial_sector_not_applicable() -> None:
    context = ctx_a(
        flow_a("operating_profit", "200"),
        flow_a("finance_costs", "25"),
        industry_code="651",  # division 65 = 보험업
    )
    result = DEFS_A["interest_coverage_ratio"].compute(context)
    assert result.status == "not_applicable"
    assert result.reason_code == REASON_NOT_APPLICABLE_SECTOR


# --- asset_turnover: 매출액 / 평균자산 (Piotroski 재사용) -------------------------


def test_asset_turnover_hand_calculated() -> None:
    context = ctx_a(
        flow_a("revenue", "1800"),
        obs_a("total_assets", "2000", CURRENT_END),
        obs_a("total_assets", "1600", PRIOR_END),
    )
    result = DEFS_A["asset_turnover_ratio"].compute(context)
    assert (Decimal("2000") + Decimal("1600")) / 2 == Decimal("1800")
    assert result.status == "ok"
    assert result.value == Decimal("1")


def test_asset_turnover_hand_calculated_fraction() -> None:
    context = ctx_a(
        flow_a("revenue", "900"),
        obs_a("total_assets", "900", CURRENT_END),
        obs_a("total_assets", "700", PRIOR_END),
    )
    result = DEFS_A["asset_turnover_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("900") / Decimal("800")
    assert result.value == Decimal("1.125")


# --- Cross-cutting policies (catalog A) -------------------------------------------


def test_financial_sector_still_computes_roe() -> None:
    context = ctx_a(
        flow_a("net_income", "120"),
        obs_a("total_equity", "1000", CURRENT_END),
        obs_a("total_equity", "800", PRIOR_END),
        industry_code="641",
    )
    result = DEFS_A["return_on_equity"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("120") / Decimal("900")


def test_conflicting_values_same_period_end_is_invalid_input() -> None:
    # Adversarial: restated duplicate leaking through snapshot selection must
    # never be silently picked.
    context = ctx_a(
        flow_a("net_income", "120"),
        flow_a("net_income", "999", receipt_no="20250201000002"),
        obs_a("total_equity", "1000", CURRENT_END),
        obs_a("total_equity", "800", PRIOR_END),
    )
    result = DEFS_A["return_on_equity"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_CONFLICTING_VALUES


def test_identical_duplicate_values_are_deduplicated() -> None:
    # Same value restated unchanged is not a conflict.
    context = ctx_a(
        flow_a("net_income", "120"),
        flow_a("net_income", "120", receipt_no="20250201000002"),
        obs_a("total_equity", "1000", CURRENT_END),
        obs_a("total_equity", "800", PRIOR_END),
    )
    result = DEFS_A["return_on_equity"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("120") / Decimal("900")


def test_result_metadata_and_evidence() -> None:
    context = ctx_a(
        flow_a("net_income", "120"),
        obs_a("total_equity", "1000", CURRENT_END),
        obs_a("total_equity", "800", PRIOR_END, receipt_no="20240101000001"),
    )
    result = DEFS_A["return_on_equity"].compute(context)
    assert result.code == "return_on_equity"
    assert result.formula_version == FORMULA_SET_VERSION
    assert result.subject == Subject(CorporationId(1))
    assert result.reason_code is None
    # Evidence = distinct receipt numbers of the input facts, sorted.
    assert result.evidence_ids == ("20240101000001", "20250101000001")


def test_catalog_a_shape_matches_future_engine_contract() -> None:
    assert CATALOG_A_CODES == (
        "return_on_equity",
        "return_on_assets",
        "operating_profit_margin",
        "net_profit_margin",
        "gross_profit_margin",
        "debt_to_equity_ratio",
        "current_ratio",
        "interest_coverage_ratio",
        "asset_turnover_ratio",
    )
    assert FORMULA_SET_VERSION == "1"
    for definition in CATALOG_A:
        assert isinstance(definition.code, str)
        assert definition.version == FORMULA_SET_VERSION
        assert callable(definition.compute)


def test_compute_company_indicators_runs_whole_catalog() -> None:
    context = ctx_a(
        flow_a("net_income", "120"),
        flow_a("operating_profit", "150"),
        flow_a("gross_profit", "400"),
        flow_a("revenue", "1000"),
        flow_a("finance_costs", "25"),
        obs_a("total_assets", "2000", CURRENT_END),
        obs_a("total_assets", "1600", PRIOR_END),
        obs_a("total_equity", "1000", CURRENT_END),
        obs_a("total_equity", "800", PRIOR_END),
        obs_a("total_liabilities", "600", CURRENT_END),
        obs_a("current_assets", "300", CURRENT_END),
        obs_a("current_liabilities", "150", CURRENT_END),
    )
    results = compute_company_indicators(context, CATALOG_A)
    assert [r.code for r in results] == list(CATALOG_A_CODES)
    assert all(r.status == "ok" for r in results)


# --- Integration: AccountResolver -> metric_observations -> formulas (ROE) --------


def make_fact_a(
    *,
    statement_kind: str,
    source_account_id: str,
    account_name: str,
    amount: str,
    period_end: date,
    period_role: str = "current",
    receipt_no: str = "20250101000001",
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
        period_start=None if statement_kind == "BS" else YEAR_START,
        period_end=period_end,
        amount=Decimal(amount),
        currency="KRW",
        unit_multiplier=1,
        source_value_text=amount,
    )


def test_end_to_end_from_facts_to_roe() -> None:
    facts = [
        make_fact_a(
            statement_kind="BS",
            source_account_id="ifrs-full_Equity",
            account_name="자본총계",
            amount="1000",
            period_end=CURRENT_END,
        ),
        make_fact_a(
            statement_kind="BS",
            source_account_id="ifrs-full_Equity",
            account_name="자본총계",
            amount="800",
            period_end=PRIOR_END,
            period_role="comparative",
        ),
        make_fact_a(
            statement_kind="IS",
            source_account_id="ifrs-full_ProfitLoss",
            account_name="당기순이익",
            amount="120",
            period_end=CURRENT_END,
        ),
    ]
    resolutions = AccountResolver().resolve(facts)
    context = ctx_a(*metric_observations(resolutions))
    result = DEFS_A["return_on_equity"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("120") / Decimal("900")
    assert result.evidence_ids == ("20250101000001",)


# --- revenue_yoy / operating_income_yoy / net_income_yoy (catalog B) -------------


def test_revenue_yoy_hand_calculated() -> None:
    context = ctx_b(
        flow_b("revenue", "1200", END_2024, start=START_2024),
        flow_b("revenue", "1000", END_2023, start=START_2023, role="comparative"),
    )
    result = DEFS_B["revenue_year_over_year_growth"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("0.2")  # (1200 - 1000) / 1000
    assert result.effective_date == END_2024
    assert result.basis == BASIS_ANNUAL
    assert result.unit == UNIT_RATIO
    # Both flows came from the same filing (당기 + 전기 columns).
    assert result.evidence_ids == (RECEIPT_2024,)


def test_operating_income_yoy_hand_calculated() -> None:
    context = ctx_b(
        flow_b("operating_profit", "150", END_2024, start=START_2024),
        flow_b("operating_profit", "100", END_2023, start=START_2023, role="comparative"),
    )
    result = DEFS_B["operating_profit_year_over_year_growth"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("0.5")


def test_net_income_yoy_negative_current_is_ok() -> None:
    context = ctx_b(
        flow_b("net_income", "-50", END_2024, start=START_2024),
        flow_b("net_income", "100", END_2023, start=START_2023, role="comparative"),
    )
    result = DEFS_B["net_income_year_over_year_growth"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("-1.5")  # (-50 - 100) / 100


def test_yoy_missing_metric() -> None:
    context = ctx_b(flow_b("operating_profit", "150", END_2024, start=START_2024))
    result = DEFS_B["revenue_year_over_year_growth"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_METRIC
    assert result.value is None


def test_yoy_quarterly_flow_never_used() -> None:
    context = ctx_b(
        obs_b("revenue", "900", END_2024, semantics="quarter"),
        flow_b("revenue", "1000", END_2023, start=START_2023),
    )
    result = DEFS_B["revenue_year_over_year_growth"].compute(context)
    # Only one ANNUAL flow exists; the quarter can never substitute (no TTM).
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_PRIOR_PERIOD


def test_yoy_prior_year_missing() -> None:
    context = ctx_b(flow_b("revenue", "1200", END_2024, start=START_2024))
    result = DEFS_B["revenue_year_over_year_growth"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_PRIOR_PERIOD


def test_yoy_fiscal_month_change_period_end_outside_window() -> None:
    # Fiscal-month change: the previous fiscal year ends 2024-03-31, only 275
    # days before the current end - not the same annual period a year earlier.
    context = ctx_b(
        flow_b("revenue", "1200", END_2024, start=START_2024),
        flow_b("revenue", "1000", date(2024, 3, 31), start=date(2023, 4, 1), role="comparative"),
    )
    result = DEFS_B["revenue_year_over_year_growth"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_PRIOR_PERIOD


def test_yoy_fiscal_month_change_transition_period_incompatible() -> None:
    # Sharper case: period ends ARE ~1 year apart, but the prior "annual"
    # period is a 9-month transition period (2023-04-01..2023-12-31) after a
    # fiscal-month change - durations are incompatible, never compare naively.
    context = ctx_b(
        flow_b("revenue", "1200", END_2024, start=START_2024),
        flow_b("revenue", "900", END_2023, start=date(2023, 4, 1), role="comparative"),
    )
    assert (END_2024 - END_2023).days == 366  # gap window passes
    assert (END_2023 - date(2023, 4, 1)).days == 274  # but duration is 9 months
    result = DEFS_B["revenue_year_over_year_growth"].compute(context)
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
    context = ctx_b(flow_b("revenue", "1200", END_2024, start=START_2024), unknown_duration)
    result = DEFS_B["revenue_year_over_year_growth"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_INCOMPATIBLE_DURATION


def test_yoy_prior_zero_is_missing() -> None:
    context = ctx_b(
        flow_b("revenue", "1200", END_2024, start=START_2024),
        flow_b("revenue", "0", END_2023, start=START_2023, role="comparative"),
    )
    result = DEFS_B["revenue_year_over_year_growth"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_ZERO_DENOMINATOR


def test_yoy_prior_negative_is_invalid_input() -> None:
    # A loss-making base flips the sign of the growth rate - not meaningful.
    context = ctx_b(
        flow_b("operating_profit", "50", END_2024, start=START_2024),
        flow_b("operating_profit", "-100", END_2023, start=START_2023, role="comparative"),
    )
    result = DEFS_B["operating_profit_year_over_year_growth"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_NEGATIVE_DENOMINATOR


def test_yoy_uses_latest_two_years_when_three_present() -> None:
    context = ctx_b(
        flow_b("revenue", "1200", END_2024, start=START_2024),
        flow_b("revenue", "1000", END_2023, start=START_2023, role="comparative"),
        flow_b("revenue", "800", END_2022, start=START_2022, receipt_no=RECEIPT_2023),
    )
    result = DEFS_B["revenue_year_over_year_growth"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("0.2")  # 2023 vs 2024, never 2022
    assert result.effective_date == END_2024


def test_yoy_conflicting_current_values_is_invalid_input() -> None:
    # Adversarial: a restated duplicate leaking through snapshot selection.
    context = ctx_b(
        flow_b("revenue", "1200", END_2024, start=START_2024),
        flow_b("revenue", "999", END_2024, start=START_2024, receipt_no=RECEIPT_2023),
        flow_b("revenue", "1000", END_2023, start=START_2023, role="comparative"),
    )
    result = DEFS_B["revenue_year_over_year_growth"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_CONFLICTING_VALUES


# --- revenue_cagr_3y (catalog B) --------------------------------------------------


def test_revenue_cagr_3y_hand_calculated() -> None:
    context = ctx_b(
        flow_b("revenue", "1331", END_2024, start=START_2024),
        flow_b("revenue", "1100", END_2023, start=START_2023, role="comparative"),
        flow_b("revenue", "1000", END_2021, start=START_2021, receipt_no=RECEIPT_2022),
    )
    result = DEFS_B["revenue_compound_annual_growth_rate_3year"].compute(context)
    # Hand check: (1331/1000) ** (1/3) - 1 == 1.1 - 1 == 0.1 (1.331 == 1.1**3).
    expected = (Decimal("1331") / Decimal("1000")) ** (Decimal(1) / 3) - 1
    assert result.status == "ok"
    assert result.value == expected
    assert abs(result.value - Decimal("0.1")) < Decimal("1e-18")
    assert result.effective_date == END_2024
    assert result.evidence_ids == (RECEIPT_2022, RECEIPT_2024)


def test_revenue_cagr_3y_decline() -> None:
    context = ctx_b(
        flow_b("revenue", "512", END_2024, start=START_2024),
        flow_b("revenue", "1000", END_2021, start=START_2021, receipt_no=RECEIPT_2022),
    )
    result = DEFS_B["revenue_compound_annual_growth_rate_3year"].compute(context)
    # Hand check: (512/1000) ** (1/3) - 1 == 0.8 - 1 == -0.2.
    expected = (Decimal("512") / Decimal("1000")) ** (Decimal(1) / 3) - 1
    assert result.status == "ok"
    assert result.value == expected
    assert abs(result.value - Decimal("-0.2")) < Decimal("1e-18")


def test_revenue_cagr_3y_current_zero_is_minus_one() -> None:
    context = ctx_b(
        flow_b("revenue", "0", END_2024, start=START_2024),
        flow_b("revenue", "1000", END_2021, start=START_2021, receipt_no=RECEIPT_2022),
    )
    result = DEFS_B["revenue_compound_annual_growth_rate_3year"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("-1")


def test_revenue_cagr_3y_base_missing() -> None:
    context = ctx_b(
        flow_b("revenue", "1331", END_2024, start=START_2024),
        flow_b("revenue", "1100", END_2023, start=START_2023, role="comparative"),
    )
    result = DEFS_B["revenue_compound_annual_growth_rate_3year"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_PRIOR_PERIOD


def test_revenue_cagr_3y_base_zero_is_missing() -> None:
    context = ctx_b(
        flow_b("revenue", "100", END_2024, start=START_2024),
        flow_b("revenue", "0", END_2021, start=START_2021, receipt_no=RECEIPT_2022),
    )
    result = DEFS_B["revenue_compound_annual_growth_rate_3year"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_ZERO_DENOMINATOR


def test_revenue_cagr_3y_base_negative_is_invalid_input() -> None:
    context = ctx_b(
        flow_b("revenue", "100", END_2024, start=START_2024),
        flow_b("revenue", "-1000", END_2021, start=START_2021, receipt_no=RECEIPT_2022),
    )
    result = DEFS_B["revenue_compound_annual_growth_rate_3year"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_NEGATIVE_DENOMINATOR


def test_revenue_cagr_3y_current_negative_is_invalid_input() -> None:
    # Negative revenue is malformed AND would make the fractional power
    # undefined - it must never reach Decimal.__pow__ (InvalidOperation).
    context = ctx_b(
        flow_b("revenue", "-100", END_2024, start=START_2024),
        flow_b("revenue", "1000", END_2021, start=START_2021, receipt_no=RECEIPT_2022),
    )
    result = DEFS_B["revenue_compound_annual_growth_rate_3year"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_NEGATIVE_FLOW_VALUE


def test_revenue_cagr_3y_incompatible_durations() -> None:
    context = ctx_b(
        flow_b("revenue", "1331", END_2024, start=START_2024),
        flow_b("revenue", "1000", END_2021, start=date(2021, 7, 1), receipt_no=RECEIPT_2022),
    )
    result = DEFS_B["revenue_compound_annual_growth_rate_3year"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_INCOMPATIBLE_DURATION


# --- operating_cf / fcf / cf_to_net_income (catalog B) ----------------------------


def test_operating_cf_passthrough() -> None:
    context = ctx_b(flow_b("operating_cash_flow", "250", END_2024, start=START_2024))
    result = DEFS_B["operating_cash_flow"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("250")
    assert result.unit == "KRW"  # statement currency, not a ratio
    assert result.effective_date == END_2024


def test_operating_cf_negative_is_ok() -> None:
    context = ctx_b(flow_b("operating_cash_flow", "-30", END_2024, start=START_2024))
    result = DEFS_B["operating_cash_flow"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("-30")


def test_operating_cf_missing() -> None:
    context = ctx_b(flow_b("revenue", "100", END_2024, start=START_2024))
    result = DEFS_B["operating_cash_flow"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_METRIC
    assert result.unit == ""  # no observation -> no currency to report


def test_fcf_hand_calculated_negative_capex() -> None:
    # DART convention: 유형자산의 취득 is stored as a NEGATIVE outflow.
    context = ctx_b(
        flow_b("operating_cash_flow", "250", END_2024, start=START_2024),
        flow_b("purchase_of_property_plant_and_equipment", "-80", END_2024, start=START_2024),
    )
    result = DEFS_B["free_cash_flow"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("170")  # 250 - abs(-80)
    assert result.unit == "KRW"
    assert result.evidence_ids == (RECEIPT_2024,)


def test_fcf_positive_capex_sign_variant_same_result_and_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Adversarial sign variant: a POSITIVE raw capex breaks the convention.
    # abs() must yield the identical FCF, and the anomaly must hit the log.
    context = ctx_b(
        flow_b("operating_cash_flow", "250", END_2024, start=START_2024),
        flow_b("purchase_of_property_plant_and_equipment", "80", END_2024, start=START_2024),
    )
    with caplog.at_level(
        logging.INFO, logger="mystock.compute.l2a.formula.statements.cash_flow.free_cash_flow"
    ):
        result = DEFS_B["free_cash_flow"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("170")
    assert any(
        "raw value positive" in record.message for record in caplog.records
    )


def test_fcf_zero_capex() -> None:
    context = ctx_b(
        flow_b("operating_cash_flow", "250", END_2024, start=START_2024),
        flow_b("purchase_of_property_plant_and_equipment", "0", END_2024, start=START_2024),
    )
    result = DEFS_B["free_cash_flow"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("250")


def test_fcf_missing_capex() -> None:
    context = ctx_b(flow_b("operating_cash_flow", "250", END_2024, start=START_2024))
    result = DEFS_B["free_cash_flow"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_METRIC


def test_fcf_capex_other_period_not_used() -> None:
    # capex exists only for the PRIOR year - it must not pair with current CF.
    context = ctx_b(
        flow_b("operating_cash_flow", "250", END_2024, start=START_2024),
        flow_b(
            "purchase_of_property_plant_and_equipment",
            "-80",
            END_2023,
            start=START_2023,
            role="comparative",
        ),
    )
    result = DEFS_B["free_cash_flow"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_METRIC


def test_fcf_conflicting_capex_is_invalid_input() -> None:
    context = ctx_b(
        flow_b("operating_cash_flow", "250", END_2024, start=START_2024),
        flow_b("purchase_of_property_plant_and_equipment", "-80", END_2024, start=START_2024),
        flow_b(
            "purchase_of_property_plant_and_equipment",
            "-85",
            END_2024,
            start=START_2024,
            receipt_no=RECEIPT_2023,
        ),
    )
    result = DEFS_B["free_cash_flow"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_CONFLICTING_VALUES


def test_fcf_financial_sector_not_applicable() -> None:
    # No arbitrary FCF definition for banks/insurers (plan todo 12).
    context = ctx_b(
        flow_b("operating_cash_flow", "250", END_2024, start=START_2024),
        flow_b("purchase_of_property_plant_and_equipment", "-80", END_2024, start=START_2024),
        industry_code="641",
    )
    result = DEFS_B["free_cash_flow"].compute(context)
    assert result.status == "not_applicable"
    assert result.reason_code == REASON_NOT_APPLICABLE_SECTOR
    assert result.value is None


def test_cf_to_net_income_hand_calculated() -> None:
    context = ctx_b(
        flow_b("operating_cash_flow", "250", END_2024, start=START_2024),
        flow_b("net_income", "100", END_2024, start=START_2024),
    )
    result = DEFS_B["operating_cash_flow_to_net_income"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("2.5")
    assert result.unit == UNIT_RATIO


def test_cf_to_net_income_zero_denominator() -> None:
    context = ctx_b(
        flow_b("operating_cash_flow", "250", END_2024, start=START_2024),
        flow_b("net_income", "0", END_2024, start=START_2024),
    )
    result = DEFS_B["operating_cash_flow_to_net_income"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_ZERO_DENOMINATOR


def test_cf_to_net_income_negative_denominator() -> None:
    context = ctx_b(
        flow_b("operating_cash_flow", "250", END_2024, start=START_2024),
        flow_b("net_income", "-100", END_2024, start=START_2024),
    )
    result = DEFS_B["operating_cash_flow_to_net_income"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_NEGATIVE_DENOMINATOR


# --- Integration: AccountResolver -> metric_observations -> formulas (FCF/YoY) ----


def make_fact_b(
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
        make_fact_b(
            statement_kind="IS",
            source_account_id="ifrs-full_Revenue",
            account_name="매출액",
            amount="1200",
            period_end=END_2024,
            period_start=START_2024,
        ),
        make_fact_b(
            statement_kind="IS",
            source_account_id="ifrs-full_Revenue",
            account_name="매출액",
            amount="1000",
            period_end=END_2023,
            period_start=START_2023,
            period_role="comparative",
        ),
        make_fact_b(
            statement_kind="CF",
            source_account_id="ifrs-full_CashFlowsFromUsedInOperatingActivities",
            account_name="영업활동현금흐름",
            amount="250",
            period_end=END_2024,
            period_start=START_2024,
        ),
        make_fact_b(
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
    context = ctx_b(*metric_observations(resolutions))
    assert DEFS_B["free_cash_flow"].compute(context).value == Decimal("170")
    assert DEFS_B["revenue_year_over_year_growth"].compute(context).value == Decimal("0.2")
