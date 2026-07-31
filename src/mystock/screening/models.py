"""Screening spec types (plan todo 14, design-advisory section 4).

Frozen typed-Python specs only - no YAML, no string eval, ever. A spec is
pure data: FilterRule gates (pass/fail) plus ScoreTerms (weighted binary
conditions). v1 score math is FROZEN:

    term_score = weight x (1 if condition passes else 0)   # missing -> missing_score
    total      = sum(term_score)                           # max = sum(weights)

linear/percentile transforms are v2 and deliberately not represented here.
The canonical JSON + sha256 of a spec is persisted with every l2_screen_run so
any result can be traced back to the exact rules that produced it.
"""

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

FilterOperator = Literal["gt", "gte", "lt", "lte", "eq", "between"]
MissingPolicy = Literal["fail", "pass", "neutral"]

# Operators that take a single operand; "between" also needs operand_upper.
_SINGLE_OPERANDS: frozenset[str] = frozenset({"gt", "gte", "lt", "lte", "eq"})


@dataclass(frozen=True)
class FilterRule:
    """One comparison against one indicator value.

    ``operand_upper`` is only meaningful for ``between``, defined as
    lower-EXCLUSIVE / upper-INCLUSIVE: operand < value <= operand_upper
    (matches the scorecard notation "0 < price_to_earnings_ratio <= 15"). ``missing`` is the
    policy applied when the indicator has no usable value (no row or
    status != 'ok'):

    - fail:    treated as rule failed (filters) / condition not met (terms)
    - pass:    treated as rule passed
    - neutral: rule abstains - no pass/fail contribution (filters only)
    """

    indicator: str
    operator: FilterOperator
    operand: Decimal
    operand_upper: Decimal | None = None
    missing: MissingPolicy = "fail"

    def __post_init__(self) -> None:
        if self.operator == "between":
            if self.operand_upper is None:
                raise ValueError("between requires operand_upper")
            if not self.operand < self.operand_upper:
                raise ValueError("between requires operand < operand_upper")
        elif self.operator in _SINGLE_OPERANDS:
            if self.operand_upper is not None:
                raise ValueError(f"{self.operator} takes no operand_upper")
        else:
            raise ValueError(f"unknown operator: {self.operator}")

    def compare(self, value: Decimal) -> bool:
        """Pure comparison of an 'ok' value. Missing values never reach here."""
        if self.operator == "gt":
            return value > self.operand
        if self.operator == "gte":
            return value >= self.operand
        if self.operator == "lt":
            return value < self.operand
        if self.operator == "lte":
            return value <= self.operand
        if self.operator == "eq":
            return value == self.operand
        assert self.operand_upper is not None  # between, checked in __post_init__
        return self.operand < value <= self.operand_upper


@dataclass(frozen=True)
class ScoreTerm:
    """One weighted binary condition. ``transform`` is FIXED to 'binary' in v1
    (linear/percentile are v2). ``condition`` is FilterRule-shaped; its own
    ``missing`` policy is ignored for scoring - a missing value always yields
    ``missing_score`` (default 0), never a silent pass.
    """

    indicator: str
    weight: Decimal
    condition: FilterRule
    transform: Literal["binary"] = "binary"
    missing_score: Decimal = Decimal(0)

    def __post_init__(self) -> None:
        if self.transform != "binary":
            raise ValueError("v1 supports only the binary transform")
        if self.weight < 0:
            raise ValueError("weight must be non-negative")
        if self.condition.indicator != self.indicator:
            raise ValueError("condition.indicator must match term indicator")


@dataclass(frozen=True)
class ScorecardSpec:
    """A named, versioned screen: mandatory filters + weighted terms.

    ``universe`` names the composition rule set applied before screening
    (todo 15): ``"default"`` = listed common shares, preferred/financial
    exclusions, live-quote requirement (see screening/universe.py). None
    screens every corporation present in the compute run (ad-hoc specs).
    """

    name: str
    version: str
    filters: tuple[FilterRule, ...]
    terms: tuple[ScoreTerm, ...]
    universe: str | None = None


def max_score(spec: ScorecardSpec) -> Decimal:
    """Perfect score: sum of all term weights."""
    return sum((t.weight for t in spec.terms), Decimal(0))


def _rule_dict(rule: FilterRule) -> dict[str, str]:
    data: dict[str, str] = {
        "indicator": rule.indicator,
        "operator": rule.operator,
        "operand": str(rule.operand),
        "missing": rule.missing,
    }
    if rule.operand_upper is not None:
        data["operand_upper"] = str(rule.operand_upper)
    return data


def _spec_dict(spec: ScorecardSpec) -> dict[str, object]:
    return {
        "name": spec.name,
        "version": spec.version,
        "universe": spec.universe,
        "filters": [_rule_dict(r) for r in spec.filters],
        "terms": [
            {
                "indicator": t.indicator,
                "transform": t.transform,
                "weight": str(t.weight),
                "missing_score": str(t.missing_score),
                "condition": _rule_dict(t.condition),
            }
            for t in spec.terms
        ],
    }


def canonical_json(spec: ScorecardSpec) -> str:
    """Deterministic serialization: sorted keys, no whitespace, Decimal as str."""
    return json.dumps(_spec_dict(spec), sort_keys=True, separators=(",", ":"))


def spec_sha256(spec: ScorecardSpec) -> str:
    """Content hash of the canonical JSON - identical specs hash identically."""
    return hashlib.sha256(canonical_json(spec).encode("utf-8")).hexdigest()
