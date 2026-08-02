"""Static, reviewable L2a indicator registry."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

REGISTRY_VERSION = "l2a-b1-v1"


@dataclass(frozen=True)
class IndicatorDefinition:
    indicator_code: str
    formula_name: str
    period_policy: Literal["same_period", "annual_only"]
    required_statements: tuple[str, ...]


INDICATOR_REGISTRY: tuple[IndicatorDefinition, ...] = (
    IndicatorDefinition(
        "operating_profit_margin", "calculate_operating_profit_margin", "same_period", ("is",)
    ),
    IndicatorDefinition(
        "debt_to_equity_ratio", "calculate_debt_to_equity_ratio", "same_period", ("bs",)
    ),
    IndicatorDefinition(
        "return_on_equity", "calculate_return_on_equity", "annual_only", ("bs", "is")
    ),
)
REGISTRY: dict[str, IndicatorDefinition] = {
    item.indicator_code: item for item in INDICATOR_REGISTRY
}


def registry_fingerprint() -> str:
    import hashlib
    import json

    payload = [item.__dict__ for item in INDICATOR_REGISTRY]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
