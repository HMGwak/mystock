"""Per-indicator module contract tests (l2a/l2b layout).

Every statements-layer (l2a) and market-layer (l2b) indicator lives in its
own module exposing DEFINITION (code, layer, terms with period semantics) and
a pure compute(context) -> IndicatorResult. Purity is enforced structurally:
the module sources must not reference IO/clock/network facilities - the
compute engine feeds inputs in, the modules only compute.
"""

import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from mystock.indicators import catalog
from mystock.indicators.catalog import ALL_DEFINITIONS, MODULE_DEFINITIONS
from mystock.indicators.models import (
    IndicatorContext,
    IndicatorResult,
    MetricObservation,
    SnapshotSpec,
    Subject,
)
from mystock.indicators.terms import FORMULA_SET_VERSION, Term

L2A_DIR = Path(__file__).parents[2] / "src" / "mystock" / "indicators" / "l2a"
L2B_DIR = Path(__file__).parents[2] / "src" / "mystock" / "indicators" / "l2b"

EXPECTED_L2A_MODULES = {
    "return_on_equity",
    "return_on_assets",
    "operating_profit_margin",
    "net_profit_margin",
    "gross_profit_margin",
    "debt_to_equity_ratio",
    "current_ratio",
    "interest_coverage_ratio",
    "asset_turnover_ratio",
    "revenue_year_over_year_growth",
    "operating_profit_year_over_year_growth",
    "net_income_year_over_year_growth",
    "revenue_compound_annual_growth_rate_3year",
    "operating_cash_flow",
    "free_cash_flow",
    "operating_cash_flow_to_net_income",
    "piotroski_score",
}
EXPECTED_L2B_MODULES = {
    "price_to_earnings_ratio",
    "price_to_book_ratio",
    "price_to_sales_ratio",
    "price_to_cash_flow_ratio",
}

# Structural purity ban-list: DB, network, file IO, clock, dynamic imports.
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


def _module_files(directory: Path) -> dict[str, Path]:
    return {
        path.stem: path
        for path in directory.glob("*.py")
        if path.stem != "__init__"
    }


def test_exact_module_set_per_layer() -> None:
    assert set(_module_files(L2A_DIR)) == EXPECTED_L2A_MODULES
    assert set(_module_files(L2B_DIR)) == EXPECTED_L2B_MODULES
    assert len(EXPECTED_L2A_MODULES) == 17
    assert len(EXPECTED_L2B_MODULES) == 4


def _import_module(layer: str, stem: str):
    return __import__(f"mystock.indicators.{layer}.{stem}", fromlist=["DEFINITION"])


@pytest.mark.parametrize("stem", sorted(EXPECTED_L2A_MODULES))
def test_l2a_module_contract(stem: str) -> None:
    module = _import_module("l2a", stem)
    assert module.DEFINITION.layer == "statements"
    assert module.DEFINITION.version == FORMULA_SET_VERSION
    assert callable(module.compute)
    assert module.DEFINITION.code == stem or stem == "piotroski_score"
    if stem == "piotroski_score":
        assert module.DEFINITION.code == "piotroski_f_score"


@pytest.mark.parametrize("stem", sorted(EXPECTED_L2B_MODULES))
def test_l2b_module_contract(stem: str) -> None:
    module = _import_module("l2b", stem)
    assert module.DEFINITION.code == stem
    assert module.DEFINITION.layer == "market"
    assert module.DEFINITION.version == FORMULA_SET_VERSION
    assert callable(module.compute)


@pytest.mark.parametrize(
    "path",
    [
        *_module_files(L2A_DIR).values(),
        *_module_files(L2B_DIR).values(),
    ],
    ids=lambda p: p.stem,
)
def test_modules_are_pure_no_io_clock_globals(path: Path) -> None:
    source = path.read_text()
    for pattern in _BANNED_PATTERNS:
        assert not re.search(pattern, source), f"{path.name}: banned pattern {pattern!r}"


def test_definitions_expose_terms_with_period_semantics() -> None:
    term_having = {
        **{stem: _import_module("l2a", stem) for stem in EXPECTED_L2A_MODULES},
        **{stem: _import_module("l2b", stem) for stem in EXPECTED_L2B_MODULES},
    }
    valid_kinds = {"flow_annual", "instant_current", "instant_average"}
    for stem, module in term_having.items():
        terms = getattr(module.DEFINITION, "terms", None)
        if terms is None:
            # Piotroski item/score definitions compose other modules' terms.
            assert stem == "piotroski_score"
            continue
        assert terms, stem
        for term in terms:
            assert isinstance(term, Term)
            assert term.kind in valid_kinds


def test_catalog_completeness_and_layer_split() -> None:
    # 21 modules, one DEFINITION each, assembled statically in catalog.py.
    assert len(MODULE_DEFINITIONS) == 21
    module_codes = {d.code for d in MODULE_DEFINITIONS}
    assert len(module_codes) == 21  # no duplicate codes across modules
    statements = {d.code for d in MODULE_DEFINITIONS if d.layer == "statements"}
    market = {d.code for d in MODULE_DEFINITIONS if d.layer == "market"}
    assert len(statements) == 17
    assert market == EXPECTED_L2B_MODULES
    # "operating_cash_flow" is BOTH a canonical metric term and an l2a
    # indicator code (the pass-through level); both must appear.
    assert "operating_cash_flow" in statements
    ocf = next(d for d in MODULE_DEFINITIONS if d.code == "operating_cash_flow")
    assert any(t.metric == "operating_cash_flow" for t in ocf.terms)
    # Full catalog: 9 catalog-A + 16 non-Piotroski catalog-B + 8 items + score
    # + 4 valuation = the historical 29 definitions.
    assert len(ALL_DEFINITIONS) == 29
    assert {d.code for d in ALL_DEFINITIONS} >= module_codes
    assert catalog.CATALOG_A_CODES == tuple(d.code for d in catalog.CATALOG_A)
    assert catalog.CATALOG_B_CODES == tuple(d.code for d in catalog.CATALOG_B)


def test_module_compute_is_pure_and_matches_definition() -> None:
    """compute(context) returns an IndicatorResult; same input -> same output."""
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
    from mystock.indicators.l2a import return_on_equity

    first = return_on_equity.compute(context)
    second = return_on_equity.compute(context)
    assert isinstance(first, IndicatorResult)
    assert first == second  # deterministic: no hidden state
    assert first.status == "ok"
    assert first.value == Decimal(180) / Decimal(1100)
    assert return_on_equity.compute == return_on_equity.DEFINITION.compute
