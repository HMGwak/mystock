"""Interest coverage = 영업이익 / 이자비용 (금융업 not_applicable).

Pure calculator: the compute engine feeds an IndicatorContext in, this module
returns the IndicatorResult. Term-resolution semantics (period selection,
averaging, zero/missing policy) live in compute/terms.py.
"""

from mystock.compute.terms import RatioDefinition, Term

DEFINITION = RatioDefinition(
    code="interest_coverage_ratio",
    numerator=Term("operating_profit", "flow_annual"),
    denominator=Term("finance_costs", "flow_annual"),
    financial_applicable=False,
)

compute = DEFINITION.compute
