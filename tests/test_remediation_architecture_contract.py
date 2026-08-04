"""Failing-first architecture contracts for the L1b/L2a remediation."""

from __future__ import annotations

import ast
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).parents[1]
PACKAGE_ROOT = PROJECT_ROOT / "mystock"

EXPECTED_L1B_TABLES = {
    "corp",
    "filing",
    "financial_provenance",
    "financial_quarantine",
    "fiscal_period",
    "fs_bs",
    "fs_cf",
    "fs_is",
    "identity_quarantine",
    "market_cap_daily",
    "meta",
    "price_daily",
    "dividend",
    "index_daily",
    "stock_beta",
    "rate_daily",
}
EXPECTED_L2A_TABLES = {
    "CFO_cfo_margin",
    "CR_current_ratio",
    "CX_capex_ratio",
    "DE_debt_to_equity_ratio",
    "EQ_equity_ratio",
    "GPM_gross_profit_margin",
    "NPM_net_profit_margin",
    "OPM_operating_profit_margin",
    "QR_quick_ratio",
    "ROA_return_on_ending_assets",
    "ROE_return_on_ending_equity",
    "CASH_cash_ratio",
    "CFD_cfo_to_debt_ratio",
    "CLR_current_liabilities_ratio",
    "COGS_cost_of_sales_ratio",
    "FCFM_fcf_margin",
    "ICR_interest_coverage_ratio",
    "ITO_inventory_turnover",
    "RTO_receivables_turnover",
    "SGA_sga_ratio",
    "TAT_total_asset_turnover",
    "FCF_free_cash_flow",
    "PBR_price_to_book_ratio",
    "PCR_price_to_cfo_ratio",
    "PER_price_earnings_ratio",
    "PSR_price_to_sales_ratio",
    "ROAA_return_on_average_assets",
    "ROAE_return_on_average_equity",
    "SGP_sga_to_gross_profit",
    "TCR_total_cost_ratio",
    "BDR_borrowings_to_assets",
    "WACC_wacc",
    "FCC_flow_cash_coverage",
    "SCC_stock_cash_coverage",
    "ROIC_return_on_invested_capital",
    "RGRW_revenue_yoy_growth",
    "OPGW_operating_profit_yoy_growth",
    "NIGW_net_income_yoy_growth",
    "SPREAD_roic_wacc_spread",
}
FORBIDDEN_IO_IMPORTS = {"httpx", "pathlib", "requests", "sqlite3", "urllib"}


def _schema_tables(path: Path) -> set[str]:
    sql = path.read_text(encoding="utf-8")
    names: set[str] = set()
    pattern = re.compile(
        r'CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:"([^"]+)"|([A-Za-z_][A-Za-z0-9_]*))',
        flags=re.IGNORECASE,
    )
    for quoted, plain in pattern.findall(sql):
        names.add(quoted or plain)
    return names


def _import_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".", 1)[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".", 1)[0])
    return roots


def test_characterization_shipped_schemas_declare_tables() -> None:
    """Retain the current invariant that both shipped schemas are nonempty."""
    storage = PACKAGE_ROOT / "manage"
    assert _schema_tables(storage / "layer1b.sql")
    assert _schema_tables(storage / "layer2a.sql")


def test_l1b_schema_uses_exact_prefix_free_table_set() -> None:
    storage = PACKAGE_ROOT / "manage"
    assert _schema_tables(storage / "layer1b.sql") == EXPECTED_L1B_TABLES


def test_l2a_schema_contains_only_current_indicator_snapshot() -> None:
    storage = PACKAGE_ROOT / "manage"
    assert _schema_tables(storage / "layer2a.sql") == EXPECTED_L2A_TABLES


def test_l2a_never_reaches_l1a_or_writable_l1b_opener() -> None:
    forbidden = ("ATTACH DATABASE", "l1a_", "open_layer1b")
    violations: list[str] = []
    for path in sorted((PACKAGE_ROOT / "l2a").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        for token in forbidden:
            if token in source:
                violations.append(f"{path.relative_to(PROJECT_ROOT)}:{token}")
    assert violations == []


def test_domain_and_formula_modules_are_io_free() -> None:
    violations: list[str] = []
    roots = [PACKAGE_ROOT / "domain", PACKAGE_ROOT / "l2a" / "formulas"]
    for root in roots:
        for path in sorted(root.rglob("*.py")):
            forbidden = _import_roots(path) & FORBIDDEN_IO_IMPORTS
            if forbidden:
                imports = ",".join(sorted(forbidden))
                violations.append(f"{path.relative_to(PROJECT_ROOT)}:{imports}")
    assert violations == []
