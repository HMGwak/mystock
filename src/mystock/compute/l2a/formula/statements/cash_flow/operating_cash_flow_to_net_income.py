"""Operating cash flow / net income = 영업CF / 당기순이익 (annual).

Pure calculator: the compute engine feeds an IndicatorContext in, this module
returns the IndicatorResult. Term-resolution semantics (period selection,
averaging, zero/missing policy) live in compute/terms.py.
"""

from mystock.compute.definitions import RatioDefinition
from mystock.compute.terms import Term

DEFINITION = RatioDefinition(
    code="operating_cash_flow_to_net_income",
    numerator=Term("operating_cash_flow", "flow_annual"),
    denominator=Term("net_income", "flow_annual"),
)

compute = DEFINITION.compute
