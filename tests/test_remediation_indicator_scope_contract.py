"""Failing-first contract for the fixed L2a indicator scope."""

from __future__ import annotations

import json
from pathlib import Path

EXPECTED_CODES = {
    "debt_to_equity_ratio",
    "operating_profit_margin",
    "return_on_ending_equity",
}


def _indicator_codes() -> tuple[str, ...]:
    map_path = Path(__file__).parents[1] / "mystock" / "reference"
    map_path /= "indicator_map.json"
    payload = json.loads(map_path.read_text(encoding="utf-8"))
    definitions = payload["indicators"]
    if isinstance(definitions, dict):
        return tuple(definitions)
    return tuple(item["code"] for item in definitions)


def test_characterization_indicator_scope_has_three_unique_codes() -> None:
    """Retain the shipped three-indicator scope during authority migration."""
    codes = _indicator_codes()
    assert len(codes) == 3
    assert len(set(codes)) == 3
    assert all(codes)


def test_indicator_scope_uses_exact_remediated_codes() -> None:
    assert set(_indicator_codes()) == EXPECTED_CODES
