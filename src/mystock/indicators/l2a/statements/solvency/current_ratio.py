"""Current ratio = 유동자산 / 유동부채 (금융업 not_applicable).

Pure calculator: the compute engine feeds an IndicatorContext in, this module
returns the IndicatorResult. Term-resolution semantics (period selection,
averaging, zero/missing policy) live in indicators/terms.py.
"""

from mystock.indicators.terms import RatioDefinition, Term

DEFINITION = RatioDefinition(
    code="current_ratio",
    numerator=Term("current_assets", "instant_current"),
    denominator=Term("current_liabilities", "instant_current"),
    financial_applicable=False,
)

compute = DEFINITION.compute
