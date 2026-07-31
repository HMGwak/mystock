"""Current ratio = 유동자산 / 유동부채 (금융업 not_applicable).

Pure calculator: the compute engine feeds an IndicatorContext in, this module
returns the IndicatorResult. Term-resolution semantics (period selection,
averaging, zero/missing policy) live in compute/terms.py.
"""

from mystock.compute.definitions import RatioDefinition
from mystock.compute.terms import Term

DEFINITION = RatioDefinition(
    code="current_ratio",
    numerator=Term("current_assets", "instant_current"),
    denominator=Term("current_liabilities", "instant_current"),
    financial_applicable=False,
)

compute = DEFINITION.compute
