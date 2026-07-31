"""Per-indicator module contract tests (l2a statements/price layout).

Every L1b-derived (L2a) indicator lives under
compute/l2a/formula/{statements,price}/... exposing DEFINITION (code, layer="l2a")
and pure compute(context). L2b is empty in v1.
"""

import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from mystock.compute import catalog
from mystock.compute.catalog import ALL_DEFINITIONS, MODULE_DEFINITIONS
from mystock.compute.context import (
    IndicatorContext,
    IndicatorResult,
    MetricObservation,
    SnapshotSpec,
    Subject,
)
from mystock.compute.definitions import ValuationDefinition
from mystock.compute.terms import FORMULA_SET_VERSION, Term

L2A_ROOT = Path(__file__).parents[2] / "src" / "mystock" / "compute" / "l2a" / "formula"
L2B_DIR = Path(__file__).parents[2] / "src" / "mystock" / "compute" / "l2b"

# leaf module stem -> import path under mystock.compute.l2a
MODULE_PATHS: dict[str, str] = {
    "return_on_equity": "statements.profitability.return_on_equity",
    "return_on_assets": "statements.profitability.return_on_assets",
    "operating_profit_margin": "statements.profitability.operating_profit_margin",
    "net_profit_margin": "statements.profitability.net_profit_margin",
    "gross_profit_margin": "statements.profitability.gross_profit_margin",
    "debt_to_equity_ratio": "statements.solvency.debt_to_equity_ratio",
    "current_ratio": "statements.solvency.current_ratio",
    "interest_coverage_ratio": "statements.solvency.interest_coverage_ratio",
    "asset_turnover_ratio": "statements.efficiency.asset_turnover_ratio",
    "revenue_year_over_year_growth": "statements.growth.revenue_year_over_year_growth",
    "operating_profit_year_over_year_growth": (
        "statements.growth.operating_profit_year_over_year_growth"
    ),
    "net_income_year_over_year_growth": "statements.growth.net_income_year_over_year_growth",
    "revenue_compound_annual_growth_rate_3year": (
        "statements.growth.revenue_compound_annual_growth_rate_3year"
    ),
    "operating_cash_flow": "statements.cash_flow.operating_cash_flow",
    "free_cash_flow": "statements.cash_flow.free_cash_flow",
    "operating_cash_flow_to_net_income": "statements.cash_flow.operating_cash_flow_to_net_income",
    "piotroski_score": "statements.quality.piotroski_score",
    "price_to_earnings_ratio": "price.valuation.price_to_earnings_ratio",
    "price_to_book_ratio": "price.valuation.price_to_book_ratio",
    "price_to_sales_ratio": "price.valuation.price_to_sales_ratio",
    "price_to_cash_flow_ratio": "price.valuation.price_to_cash_flow_ratio",
}

EXPECTED_VALUATION = {
    "price_to_earnings_ratio",
    "price_to_book_ratio",
    "price_to_sales_ratio",
    "price_to_cash_flow_ratio",
}

_BANNED_PATTERNS = (
    r"\bsqlite3\b",
    r"\bhttpx\b",
    r"\brequests\b",
    r"\burllib\b",
    r"\bsocket\b",
    r"\bopen\s*\(",
    r"\bdatetime\.now\b",
    r"\bdate\.today\b",
    r"\btime\.time\b",
    r"\btime\.sleep\b",
    r"\bimportlib\b",
    r"\b__import__\b",
    r"\bos\s*\.",
    r"\bsys\s*\.",
    r"\bglobal\b",
)


def _leaf_files() -> dict[str, Path]:
    files: dict[str, Path] = {}
    for path in L2A_ROOT.rglob("*.py"):
        if path.name == "__init__.py":
            continue
        files[path.stem] = path
    return files


def test_exact_module_set_and_tree() -> None:
    leaves = _leaf_files()
    assert set(leaves) == set(MODULE_PATHS)
    assert len(MODULE_PATHS) == 21
    # l2b has no leaf modules
    l2b_leaves = [p for p in L2B_DIR.rglob("*.py") if p.name != "__init__.py"]
    assert l2b_leaves == []
    # statements vs price split
    for stem, rel in MODULE_PATHS.items():
        path = leaves[stem]
        if stem in EXPECTED_VALUATION:
            assert "price/valuation" in path.as_posix()
            assert rel.startswith("price.valuation.")
        else:
            assert "statements/" in path.as_posix()
            assert rel.startswith("statements.")


def _import_module(stem: str):
    rel = MODULE_PATHS[stem]
    return __import__(f"mystock.compute.l2a.formula.{rel}", fromlist=["DEFINITION"])


@pytest.mark.parametrize("stem", sorted(MODULE_PATHS))
def test_l2a_module_contract(stem: str) -> None:
    module = _import_module(stem)
    assert module.DEFINITION.layer == "l2a"
    assert module.DEFINITION.version == FORMULA_SET_VERSION
    assert callable(module.compute)
    assert module.DEFINITION.code == stem or stem == "piotroski_score"
    if stem == "piotroski_score":
        assert module.DEFINITION.code == "piotroski_f_score"
    if stem in EXPECTED_VALUATION:
        assert isinstance(module.DEFINITION, ValuationDefinition)


@pytest.mark.parametrize("stem", sorted(MODULE_PATHS))
def test_modules_are_pure_no_io_clock_globals(stem: str) -> None:
    source = _leaf_files()[stem].read_text()
    for pattern in _BANNED_PATTERNS:
        assert not re.search(pattern, source), f"{stem}: banned pattern {pattern!r}"


def test_definitions_expose_terms_with_period_semantics() -> None:
    valid_kinds = {"flow_annual", "instant_current", "instant_average"}
    for stem in MODULE_PATHS:
        module = _import_module(stem)
        terms = getattr(module.DEFINITION, "terms", None)
        if terms is None:
            assert stem == "piotroski_score"
            continue
        assert terms, stem
        for term in terms:
            assert isinstance(term, Term)
            assert term.kind in valid_kinds


def test_catalog_completeness_and_layer_split() -> None:
    assert len(MODULE_DEFINITIONS) == 21
    module_codes = {d.code for d in MODULE_DEFINITIONS}
    assert len(module_codes) == 21
    l2a = {d.code for d in MODULE_DEFINITIONS if d.layer == "l2a"}
    l2b = {d.code for d in MODULE_DEFINITIONS if d.layer == "l2b"}
    assert l2a == module_codes
    assert l2b == set()
    valuation = {
        d.code for d in MODULE_DEFINITIONS if isinstance(d, ValuationDefinition)
    }
    assert valuation == EXPECTED_VALUATION
    assert "operating_cash_flow" in l2a
    ocf = next(d for d in MODULE_DEFINITIONS if d.code == "operating_cash_flow")
    assert any(t.metric == "operating_cash_flow" for t in ocf.terms)
    assert len(ALL_DEFINITIONS) == 29
    assert {d.code for d in ALL_DEFINITIONS} >= module_codes
    assert catalog.CATALOG_A_CODES == tuple(d.code for d in catalog.CATALOG_A)
    assert catalog.CATALOG_B_CODES == tuple(d.code for d in catalog.CATALOG_B)
    assert catalog.L2A_CODES == frozenset(d.code for d in ALL_DEFINITIONS)
    assert catalog.L2B_CODES == frozenset()
    assert catalog.VALUATION_CODES == EXPECTED_VALUATION


def test_module_compute_is_pure_and_matches_definition() -> None:
    context = IndicatorContext(
        subject=Subject(corporation_id=1),
        industry_code="26",
        fiscal_month=12,
        snapshot=SnapshotSpec(
            available_as_of=datetime(2025, 6, 1), ingested_through=datetime(2025, 6, 1)
        ),
        metrics=(
            MetricObservation(
                metric="net_income",
                value=Decimal("180"),
                value_semantics="annual",
                period_role="current",
                period_start=date(2025, 1, 1),
                period_end=date(2025, 12, 31),
                currency="KRW",
                receipt_no="20260101000001",
            ),
            MetricObservation(
                metric="total_equity",
                value=Decimal("1200"),
                value_semantics="instant",
                period_role="current",
                period_start=None,
                period_end=date(2025, 12, 31),
                currency="KRW",
                receipt_no="20260101000001",
            ),
            MetricObservation(
                metric="total_equity",
                value=Decimal("1000"),
                value_semantics="instant",
                period_role="current",
                period_start=None,
                period_end=date(2024, 12, 31),
                currency="KRW",
                receipt_no="20250101000001",
            ),
        ),
    )
    from mystock.compute.l2a.formula.statements.profitability import return_on_equity

    first = return_on_equity.compute(context)
    second = return_on_equity.compute(context)
    assert isinstance(first, IndicatorResult)
    assert first == second
    assert first.status == "ok"
    assert first.value == Decimal(180) / Decimal(1100)
    assert return_on_equity.compute == return_on_equity.DEFINITION.compute
