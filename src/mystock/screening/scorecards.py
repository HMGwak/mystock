"""Built-in scorecard specs (plan todo 14).

!!! PROVISIONAL - every weight and threshold below is a placeholder !!!
The user decides the real numbers later; nothing here is a recommendation.

Indicator value scale note: ratio indicators (roe, debt_ratio, current_ratio,
operating_margin, ...) are stored as plain fractions, so 200% == Decimal("2"),
10% == Decimal("0.1"). Thresholds below follow that convention.
"""

from decimal import Decimal

from mystock.screening.models import FilterRule, ScorecardSpec, ScoreTerm
from mystock.screening.universe import DEFAULT_UNIVERSE

# PLACEHOLDER: a 'financial_basic' spec for banks/insurers (KSIC 64-66) is
# planned - financials are excluded from the default universe (todo 15) until
# financial-specific indicators exist.

# PROVISIONAL weights/thresholds - user decides later (see module docstring).
# operating_margin > 0 stands in for "operating_income > 0": the v1 indicator
# catalog has no operating-income LEVEL indicator, and margin > 0 is
# equivalent whenever revenue > 0 (negative-revenue denominators already
# surface as invalid_input upstream).
DEFAULT_BALANCED = ScorecardSpec(
    name="default_balanced",
    version="1",
    universe=DEFAULT_UNIVERSE,
    filters=(
        FilterRule("debt_ratio", "lt", Decimal("2")),  # 부채비율 < 200%
        FilterRule("current_ratio", "gt", Decimal("1")),  # 유동비율 > 100%
        FilterRule("operating_margin", "gt", Decimal("0")),  # 영업익 흑자
    ),
    terms=(
        ScoreTerm(
            "roe", Decimal("0.25"), FilterRule("roe", "gte", Decimal("0.1"))
        ),  # ROE >= 10%
        ScoreTerm(
            "f_score", Decimal("0.25"), FilterRule("f_score", "gte", Decimal("6"))
        ),  # Piotroski >= 6
        ScoreTerm(
            "debt_ratio", Decimal("0.2"), FilterRule("debt_ratio", "lt", Decimal("1"))
        ),  # 부채비율 < 100%
        ScoreTerm(
            "per",
            Decimal("0.15"),
            FilterRule("per", "between", Decimal("0"), Decimal("15")),
        ),  # 0 < PER <= 15
        ScoreTerm(
            "fcf", Decimal("0.15"), FilterRule("fcf", "gt", Decimal("0"))
        ),  # FCF > 0
    ),
)

SCORECARDS: dict[str, ScorecardSpec] = {DEFAULT_BALANCED.name: DEFAULT_BALANCED}
