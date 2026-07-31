"""Canonical metrics registry tests (canonical_metrics.json SSOT).

Covers: JSON completeness, unregistered-code rejection, scorecard consistency.
"""

import pytest

from mystock.compute.account_mapping import AccountResolver
from mystock.reference.canonical_metrics import (
    CANONICAL_REGISTRY,
    DEFAULT_JSON_PATH,
    REGISTRY_VERSION,
    load_registry,
)
from mystock.screening.scorecards import SCORECARDS


def test_json_ssot_exists_and_loads() -> None:
    assert DEFAULT_JSON_PATH.is_file()
    rows = load_registry()
    assert rows == CANONICAL_REGISTRY
    assert len(rows) == 40
    kinds = {row.kind for row in rows}
    assert kinds == {"account", "indicator", "both"}


def test_registry_version_constant() -> None:
    assert REGISTRY_VERSION == "1"


def test_capex_aka_registered_for_ppe_purchase() -> None:
    row = next(
        row
        for row in CANONICAL_REGISTRY
        if row.code == "purchase_of_property_plant_and_equipment"
    )
    assert "CAPEX" in row.aka
    assert row.statement_kind == "CF"
    assert row.unit == "KRW"


def test_resolver_uses_json_without_mapping_db() -> None:
    # No mapping.db required.
    AccountResolver()


def test_registry_layer_marks_l2a() -> None:
    layers = {row.code: row.layer for row in CANONICAL_REGISTRY}
    assert set(layers.values()) == {"l2a"}
    assert {
        "price_to_earnings_ratio",
        "price_to_book_ratio",
        "price_to_sales_ratio",
        "price_to_cash_flow_ratio",
    }.issubset(layers)
    assert len(CANONICAL_REGISTRY) == 40


def test_unregistered_code_rejected_in_alias_entries() -> None:
    with pytest.raises(ValueError, match="unregistered canonical metric"):
        AccountResolver(alias_entries=(("BS", "자산총계", "bogus_metric"),))


def test_unregistered_code_rejected_in_standard_id_entries() -> None:
    with pytest.raises(ValueError, match="unregistered canonical metric"):
        AccountResolver(standard_id_entries=(("BS", "ifrs-full_Assets", "bogus_metric"),))


def test_scorecard_codes_are_registered_indicators() -> None:
    registered = {row.code: row for row in CANONICAL_REGISTRY}
    for spec in SCORECARDS.values():
        codes = [rule.indicator for rule in spec.filters]
        codes += [term.indicator for term in spec.terms]
        codes += [term.condition.indicator for term in spec.terms]
        for code in codes:
            assert code in registered, f"{spec.name} references unregistered {code}"
            row = registered[code]
            assert row.kind in ("indicator", "both"), (
                f"{spec.name} references non-indicator {code} ({row.kind})"
            )
