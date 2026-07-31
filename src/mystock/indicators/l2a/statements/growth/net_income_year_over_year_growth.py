"""Net income year-over-year growth (당기순이익, annual).

YoY growth = (current annual flow - prior annual flow) / prior annual flow.
The prior-year lookup window and duration-compatibility rule live in
indicators/terms.py (GrowthDefinition); this module only wires the metric.
"""

from mystock.indicators.terms import GrowthDefinition

DEFINITION = GrowthDefinition(code="net_income_year_over_year_growth", metric="net_income")

compute = DEFINITION.compute
