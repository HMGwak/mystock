"""Return on equity = 당기순이익 / 평균자본 (annual).

Pure calculator: the compute engine feeds an IndicatorContext in, this module
returns the IndicatorResult. Term-resolution semantics (period selection,
averaging, zero/missing policy) live in compute/terms.py.
"""

from mystock.compute.definitions import RatioDefinition
from mystock.compute.terms import Term

DEFINITION = RatioDefinition(
    code="return_on_equity",
    numerator=Term("net_income", "flow_annual"),
    denominator=Term("total_equity", "instant_average"),
)

compute = DEFINITION.compute
