"""Operating profit year-over-year growth (영업이익, annual).

YoY growth = (current annual flow - prior annual flow) / prior annual flow.
The prior-year lookup window and duration-compatibility rule live in
indicators/terms.py (GrowthDefinition); this module only wires the metric.
"""

from mystock.indicators.terms import GrowthDefinition

DEFINITION = GrowthDefinition(
    code="operating_profit_year_over_year_growth", metric="operating_profit"
)

compute = DEFINITION.compute
