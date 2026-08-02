"""Small immutable context shared by calculations and publication metadata."""

from __future__ import annotations

from dataclasses import dataclass

from mystock.l2a.registry import REGISTRY_VERSION


@dataclass(frozen=True)
class CalculationContext:
    l1b_schema_fingerprint: str
    selected_input_fingerprint: str
    formula_registry_version: str = REGISTRY_VERSION
