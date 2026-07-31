"""Net profit margin = 당기순이익 / 매출액 (annual).

Pure calculator: the compute engine feeds an IndicatorContext in, this module
returns the IndicatorResult. Term-resolution semantics (period selection,
averaging, zero/missing policy) live in indicators/terms.py.
"""

from mystock.indicators.terms import RatioDefinition, Term

DEFINITION = RatioDefinition(
    code="net_profit_margin",
    numerator=Term("net_income", "flow_annual"),
    denominator=Term("revenue", "flow_annual"),
)

compute = DEFINITION.compute
