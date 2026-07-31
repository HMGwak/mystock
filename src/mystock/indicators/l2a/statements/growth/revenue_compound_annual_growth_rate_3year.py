"""Revenue 3-year compound annual growth rate (매출액, annual).

CAGR = (current annual flow / base annual flow) ** (1/3) - 1, with the base
looked up ~3*365 days back and full-year duration compatibility enforced by
indicators/terms.py (CagrDefinition); this module only wires metric + years.
"""

from mystock.indicators.terms import CagrDefinition

DEFINITION = CagrDefinition(
    code="revenue_compound_annual_growth_rate_3year", metric="revenue", years=3
)

compute = DEFINITION.compute
