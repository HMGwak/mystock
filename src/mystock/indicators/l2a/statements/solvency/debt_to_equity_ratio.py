"""Debt-to-equity = 부채총계 / 자본총계 (금융업 not_applicable).

Pure calculator: the compute engine feeds an IndicatorContext in, this module
returns the IndicatorResult. Term-resolution semantics (period selection,
averaging, zero/missing policy) live in indicators/terms.py.
"""

from mystock.indicators.terms import RatioDefinition, Term

DEFINITION = RatioDefinition(
    code="debt_to_equity_ratio",
    numerator=Term("total_liabilities", "instant_current"),
    denominator=Term("total_equity", "instant_current"),
    financial_applicable=False,
)

compute = DEFINITION.compute
