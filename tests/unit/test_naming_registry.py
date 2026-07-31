"""Naming registry tests (mapping.db canonical_metric).

Covers: seed completeness against the frozen contract, bootstrap creation,
unregistered-code rejection by AccountResolver, and scorecard <-> registry
consistency.
"""

import sqlite3
from pathlib import Path

import pytest

from mystock.indicators.accounts import AccountResolver
from mystock.screening.scorecards import SCORECARDS
from mystock.storage.naming_registry import (
    CANONICAL_REGISTRY,
    RegistryRow,
    load_registry,
    seed_mapping_db,
)


def test_seed_completeness_matches_frozen_contract(tmp_path: Path) -> None:
    db = tmp_path / "mapping.db"
    seed_mapping_db(db)
    conn = sqlite3.connect(db)
    try:
        rows = conn.execute(
            "SELECT code, kind, name_ko, name_en, aka, statement_kind, unit, layer,"
            " added_version FROM canonical_metric ORDER BY code"
        ).fetchall()
        columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(canonical_metric)")
        }
    finally:
        conn.close()
    assert columns == {
        "code",
        "kind",
        "name_ko",
        "name_en",
        "aka",
        "statement_kind",
        "unit",
        "layer",
        "added_version",
    }
    expected = tuple(sorted(CANONICAL_REGISTRY, key=lambda row: row.code))
    assert tuple(RegistryRow(*row[:8]) for row in rows) == expected
    assert all(row[8] == "1" for row in rows)
    # The frozen contract seeds 40 codes (19 account + 1 both + 20 indicator).
    assert len(rows) == 40
    kinds = {row.kind for row in expected}
    assert kinds == {"account", "indicator", "both"}


def test_capex_aka_registered_for_ppe_purchase() -> None:
    row = next(
        row for row in CANONICAL_REGISTRY
        if row.code == "purchase_of_property_plant_and_equipment"
    )
    assert "CAPEX" in row.aka
    assert row.statement_kind == "CF"
    assert row.unit == "KRW"


def test_bootstrap_creation_when_mapping_db_missing(tmp_path: Path) -> None:
    db = tmp_path / "sub" / "mapping.db"
    rows = load_registry(db)
    assert db.exists()
    assert rows == tuple(sorted(CANONICAL_REGISTRY, key=lambda row: row.code))
    # A resolver built against the fresh registry accepts default entries.
    AccountResolver(mapping_db_path=db)


def test_registry_drift_is_rejected(tmp_path: Path) -> None:
    db = tmp_path / "mapping.db"
    seed_mapping_db(db)
    conn = sqlite3.connect(db)
    with conn:
        conn.execute("DELETE FROM canonical_metric WHERE code = 'revenue'")
    conn.close()
    with pytest.raises(RuntimeError, match="does not match the frozen fallback"):
        load_registry(db)


def test_registry_layer_marks_l2a_l2b_split() -> None:
    layers = {row.code: row.layer for row in CANONICAL_REGISTRY}
    assert set(layers.values()) == {"statements", "market"}
    # L2b (market): only the 4 market-cap-coupled valuation ratios.
    market = {code for code, layer in layers.items() if layer == "market"}
    assert market == {
        "price_to_earnings_ratio",
        "price_to_book_ratio",
        "price_to_sales_ratio",
        "price_to_cash_flow_ratio",
    }
    # L2a (statements): all accounts and every other indicator.
    assert all(
        row.layer == "statements"
        for row in CANONICAL_REGISTRY
        if row.kind in ("account", "both") or row.code not in market
    )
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
