"""Formula catalog A tests: hand-calculated values, missing/zero/sector policies.

All cases are annual basis. Expected values are hand-calculated Decimals;
repeating results are asserted against the identical Decimal division, which
is deterministic under the default decimal context (precision 28).
"""

from datetime import date, datetime
from decimal import Decimal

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
    REASON_MISSING_METRIC,
    REASON_MISSING_PRIOR_PERIOD,
    REASON_NEGATIVE_DENOMINATOR,
    REASON_NOT_APPLICABLE_SECTOR,
    REASON_ZERO_DENOMINATOR,
    UNIT_RATIO,
)
from mystock.domain import CorporationId, FinancialFact, ValueSemantics

DEFS: dict[str, RatioDefinition] = {d.code: d for d in CATALOG_A}

CURRENT_END = date(2024, 12, 31)
PRIOR_END = date(2023, 12, 31)  # gap to CURRENT_END = 366 days (within 300-400)
YEAR_START = date(2024, 1, 1)
SNAPSHOT = SnapshotSpec(available_as_of=datetime(2025, 6, 1), ingested_through=datetime(2025, 6, 1))


def obs(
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


def flow(
    metric: CanonicalMetric,
    value: str,
    period_end: date = CURRENT_END,
    *,
    role: str = "current",
    receipt_no: str = "20250101000001",
) -> MetricObservation:
    return obs(metric, value, period_end, semantics="annual", role=role, receipt_no=receipt_no)


def ctx(*metrics: MetricObservation, industry_code: str | None = "26") -> IndicatorContext:
    # KSIC 26 = electronic components manufacturing (non-financial).
    return IndicatorContext(
        subject=Subject(CorporationId(1)),
        industry_code=industry_code,
        fiscal_month=12,
        snapshot=SNAPSHOT,
        metrics=metrics,
    )


# --- roe: 당기순이익 / 평균자본 -------------------------------------------------


def test_roe_hand_calculated() -> None:
    context = ctx(
        flow("net_income", "120"),
        obs("total_equity", "1000", CURRENT_END),
        obs("total_equity", "800", PRIOR_END, role="comparative"),
    )
    result = DEFS["return_on_equity"].compute(context)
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
    context = ctx(
        flow("net_income", "-50"),
        obs("total_equity", "1000", CURRENT_END),
        obs("total_equity", "800", PRIOR_END),
    )
    result = DEFS["return_on_equity"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("-50") / Decimal("900")


def test_roe_prior_equity_missing() -> None:
    context = ctx(flow("net_income", "120"), obs("total_equity", "1000", CURRENT_END))
    result = DEFS["return_on_equity"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_PRIOR_PERIOD
    assert result.value is None


def test_roe_quarter_end_instant_is_not_a_prior() -> None:
    # A Q3 instant (gap ~92 days) must never be averaged as the prior annual end.
    context = ctx(
        flow("net_income", "120"),
        obs("total_equity", "1000", CURRENT_END),
        obs("total_equity", "950", date(2024, 9, 30)),
    )
    result = DEFS["return_on_equity"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_PRIOR_PERIOD


def test_roe_skips_semiannual_instant_for_year_ago_prior() -> None:
    # Half-year instant (184d gap) is excluded; the 366d-gap year end wins.
    context = ctx(
        flow("net_income", "120"),
        obs("total_equity", "1000", CURRENT_END),
        obs("total_equity", "900", date(2024, 6, 30)),
        obs("total_equity", "800", PRIOR_END, role="comparative"),
    )
    result = DEFS["return_on_equity"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("120") / Decimal("900")


def test_roe_zero_average_equity_is_missing() -> None:
    # QA failure case: equity = 0 -> missing + reason_code, never 0/0 = 0.
    context = ctx(
        flow("net_income", "120"),
        obs("total_equity", "0", CURRENT_END),
        obs("total_equity", "0", PRIOR_END),
    )
    result = DEFS["return_on_equity"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_ZERO_DENOMINATOR


def test_roe_negative_equity_is_invalid_input() -> None:
    # Adversarial: capital impairment makes the ratio meaningless.
    context = ctx(
        flow("net_income", "120"),
        obs("total_equity", "-1000", CURRENT_END),
        obs("total_equity", "-800", PRIOR_END),
    )
    result = DEFS["return_on_equity"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_NEGATIVE_DENOMINATOR


def test_roe_missing_net_income() -> None:
    context = ctx(obs("total_equity", "1000", CURRENT_END), obs("total_equity", "800", PRIOR_END))
    result = DEFS["return_on_equity"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_METRIC


def test_roe_quarterly_flow_never_used() -> None:
    # Only a quarterly net_income exists -> no annual flow -> missing (no TTM).
    context = ctx(
        obs("net_income", "90", date(2024, 9, 30), semantics="quarter"),
        obs("total_equity", "1000", CURRENT_END),
        obs("total_equity", "800", PRIOR_END),
    )
    result = DEFS["return_on_equity"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_METRIC


# --- roa: 당기순이익 / 평균자산 -------------------------------------------------


def test_roa_hand_calculated() -> None:
    context = ctx(
        flow("net_income", "60"),
        obs("total_assets", "2000", CURRENT_END),
        obs("total_assets", "1600", PRIOR_END),
    )
    result = DEFS["return_on_assets"].compute(context)
    assert (Decimal("1600") + Decimal("2000")) / 2 == Decimal("1800")
    assert result.status == "ok"
    assert result.value == Decimal("60") / Decimal("1800")


def test_roa_prior_assets_missing() -> None:
    context = ctx(flow("net_income", "60"), obs("total_assets", "2000", CURRENT_END))
    result = DEFS["return_on_assets"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_PRIOR_PERIOD


# --- operating_margin / net_margin / gross_margin -------------------------------


def test_operating_margin_hand_calculated() -> None:
    context = ctx(flow("operating_profit", "150"), flow("revenue", "1000"))
    result = DEFS["operating_profit_margin"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("0.15")


def test_operating_margin_loss() -> None:
    context = ctx(flow("operating_profit", "-20"), flow("revenue", "400"))
    result = DEFS["operating_profit_margin"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("-0.05")


def test_net_margin_hand_calculated() -> None:
    context = ctx(flow("net_income", "75"), flow("revenue", "1500"))
    result = DEFS["net_profit_margin"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("0.05")


def test_net_margin_zero_revenue_is_missing() -> None:
    context = ctx(flow("net_income", "75"), flow("revenue", "0"))
    result = DEFS["net_profit_margin"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_ZERO_DENOMINATOR


def test_gross_margin_hand_calculated() -> None:
    context = ctx(flow("gross_profit", "400"), flow("revenue", "1000"))
    result = DEFS["gross_profit_margin"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("0.4")


def test_gross_margin_missing_gross_profit() -> None:
    context = ctx(flow("revenue", "1000"))
    result = DEFS["gross_profit_margin"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_MISSING_METRIC


def test_margins_use_latest_annual_flow_when_two_years_present() -> None:
    # Comparative (전기) annual flow of a later filing competes on period_end.
    context = ctx(
        flow("revenue", "1000", CURRENT_END),
        flow("revenue", "800", PRIOR_END, role="comparative"),
        flow("operating_profit", "150", CURRENT_END),
        flow("operating_profit", "80", PRIOR_END, role="comparative"),
    )
    result = DEFS["operating_profit_margin"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("0.15")
    assert result.effective_date == CURRENT_END


# --- debt_ratio: 부채총계 / 자본총계 ---------------------------------------------


def test_debt_ratio_hand_calculated() -> None:
    context = ctx(
        obs("total_liabilities", "600", CURRENT_END),
        obs("total_equity", "400", CURRENT_END),
    )
    result = DEFS["debt_to_equity_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("1.5")


def test_debt_ratio_zero_equity_is_missing() -> None:
    context = ctx(
        obs("total_liabilities", "600", CURRENT_END),
        obs("total_equity", "0", CURRENT_END),
    )
    result = DEFS["debt_to_equity_ratio"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_ZERO_DENOMINATOR


def test_debt_ratio_financial_sector_not_applicable() -> None:
    # KSIC 641 = 은행 (division 64).
    context = ctx(
        obs("total_liabilities", "600", CURRENT_END),
        obs("total_equity", "400", CURRENT_END),
        industry_code="641",
    )
    result = DEFS["debt_to_equity_ratio"].compute(context)
    assert result.status == "not_applicable"
    assert result.reason_code == REASON_NOT_APPLICABLE_SECTOR
    assert result.value is None


# --- current_ratio: 유동자산 / 유동부채 ------------------------------------------


def test_current_ratio_hand_calculated() -> None:
    context = ctx(
        obs("current_assets", "300", CURRENT_END),
        obs("current_liabilities", "150", CURRENT_END),
    )
    result = DEFS["current_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("2")


def test_current_ratio_financial_sector_not_applicable() -> None:
    context = ctx(
        obs("current_assets", "300", CURRENT_END),
        obs("current_liabilities", "150", CURRENT_END),
        industry_code="662",  # division 66 = 금융 보조업
    )
    result = DEFS["current_ratio"].compute(context)
    assert result.status == "not_applicable"
    assert result.reason_code == REASON_NOT_APPLICABLE_SECTOR


# --- interest_coverage: 영업이익 / 이자비용 --------------------------------------


def test_interest_coverage_hand_calculated() -> None:
    context = ctx(flow("operating_profit", "200"), flow("finance_costs", "25"))
    result = DEFS["interest_coverage_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("8")


def test_interest_coverage_zero_expense_is_missing() -> None:
    # Coverage is undefined at zero interest expense; never substitute 0.
    context = ctx(flow("operating_profit", "200"), flow("finance_costs", "0"))
    result = DEFS["interest_coverage_ratio"].compute(context)
    assert result.status == "missing"
    assert result.reason_code == REASON_ZERO_DENOMINATOR


def test_interest_coverage_financial_sector_not_applicable() -> None:
    context = ctx(
        flow("operating_profit", "200"),
        flow("finance_costs", "25"),
        industry_code="651",  # division 65 = 보험업
    )
    result = DEFS["interest_coverage_ratio"].compute(context)
    assert result.status == "not_applicable"
    assert result.reason_code == REASON_NOT_APPLICABLE_SECTOR


# --- asset_turnover: 매출액 / 평균자산 (Piotroski 재사용) -------------------------


def test_asset_turnover_hand_calculated() -> None:
    context = ctx(
        flow("revenue", "1800"),
        obs("total_assets", "2000", CURRENT_END),
        obs("total_assets", "1600", PRIOR_END),
    )
    result = DEFS["asset_turnover_ratio"].compute(context)
    assert (Decimal("2000") + Decimal("1600")) / 2 == Decimal("1800")
    assert result.status == "ok"
    assert result.value == Decimal("1")


def test_asset_turnover_hand_calculated_fraction() -> None:
    context = ctx(
        flow("revenue", "900"),
        obs("total_assets", "900", CURRENT_END),
        obs("total_assets", "700", PRIOR_END),
    )
    result = DEFS["asset_turnover_ratio"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("900") / Decimal("800")
    assert result.value == Decimal("1.125")


# --- Cross-cutting policies -------------------------------------------------------


def test_financial_sector_still_computes_roe() -> None:
    context = ctx(
        flow("net_income", "120"),
        obs("total_equity", "1000", CURRENT_END),
        obs("total_equity", "800", PRIOR_END),
        industry_code="641",
    )
    result = DEFS["return_on_equity"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("120") / Decimal("900")


def test_conflicting_values_same_period_end_is_invalid_input() -> None:
    # Adversarial: restated duplicate leaking through snapshot selection must
    # never be silently picked.
    context = ctx(
        flow("net_income", "120"),
        flow("net_income", "999", receipt_no="20250201000002"),
        obs("total_equity", "1000", CURRENT_END),
        obs("total_equity", "800", PRIOR_END),
    )
    result = DEFS["return_on_equity"].compute(context)
    assert result.status == "invalid_input"
    assert result.reason_code == REASON_CONFLICTING_VALUES


def test_identical_duplicate_values_are_deduplicated() -> None:
    # Same value restated unchanged is not a conflict.
    context = ctx(
        flow("net_income", "120"),
        flow("net_income", "120", receipt_no="20250201000002"),
        obs("total_equity", "1000", CURRENT_END),
        obs("total_equity", "800", PRIOR_END),
    )
    result = DEFS["return_on_equity"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("120") / Decimal("900")


def test_result_metadata_and_evidence() -> None:
    context = ctx(
        flow("net_income", "120"),
        obs("total_equity", "1000", CURRENT_END),
        obs("total_equity", "800", PRIOR_END, receipt_no="20240101000001"),
    )
    result = DEFS["return_on_equity"].compute(context)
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
    context = ctx(
        flow("net_income", "120"),
        flow("operating_profit", "150"),
        flow("gross_profit", "400"),
        flow("revenue", "1000"),
        flow("finance_costs", "25"),
        obs("total_assets", "2000", CURRENT_END),
        obs("total_assets", "1600", PRIOR_END),
        obs("total_equity", "1000", CURRENT_END),
        obs("total_equity", "800", PRIOR_END),
        obs("total_liabilities", "600", CURRENT_END),
        obs("current_assets", "300", CURRENT_END),
        obs("current_liabilities", "150", CURRENT_END),
    )
    results = compute_company_indicators(context, CATALOG_A)
    assert [r.code for r in results] == list(CATALOG_A_CODES)
    assert all(r.status == "ok" for r in results)


# --- Integration: AccountResolver -> metric_observations -> formulas --------------


def make_fact(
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
        make_fact(
            statement_kind="BS",
            source_account_id="ifrs-full_Equity",
            account_name="자본총계",
            amount="1000",
            period_end=CURRENT_END,
        ),
        make_fact(
            statement_kind="BS",
            source_account_id="ifrs-full_Equity",
            account_name="자본총계",
            amount="800",
            period_end=PRIOR_END,
            period_role="comparative",
        ),
        make_fact(
            statement_kind="IS",
            source_account_id="ifrs-full_ProfitLoss",
            account_name="당기순이익",
            amount="120",
            period_end=CURRENT_END,
        ),
    ]
    resolutions = AccountResolver().resolve(facts)
    context = ctx(*metric_observations(resolutions))
    result = DEFS["return_on_equity"].compute(context)
    assert result.status == "ok"
    assert result.value == Decimal("120") / Decimal("900")
    assert result.evidence_ids == ("20250101000001",)
